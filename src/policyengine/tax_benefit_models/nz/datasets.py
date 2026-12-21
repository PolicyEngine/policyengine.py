"""Load Microcosm-NZ person, family and household tables for the Axiom pilot.

Microcosm stores calibrated weights on households. Each person inherits their
household's weight, and each family inherits its members' common weight.
"""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np
import pandas as pd
from microdf import MicroDataFrame
from pydantic import Field

from policyengine.core import Dataset, YearData


def _read_table(store: pd.HDFStore, key: str) -> pd.DataFrame:
    if not hasattr(store.get_storer(key).attrs, "_microcosm_frame_table_codec"):
        return store[key]
    try:
        from microcosm.frame.materialize import read_frame_table
    except ImportError as error:
        raise ImportError(
            f"Reading the encoded New Zealand {key} table requires microcosm-frame "
            "(PolicyEngine/microcosm, packages/microcosm-frame) from a compatible "
            "source checkout."
        ) from error
    return read_frame_table(store, key)


def _membership(rows: pd.DataFrame, group: pd.DataFrame, entity: str) -> np.ndarray:
    """Return row positions without promoting mixed signed/unsigned IDs to floats."""
    column = f"person_{entity}_id"
    ids = pd.Index(group[f"{entity}_id"], dtype=object)
    positions = ids.get_indexer(pd.Index(rows[column], dtype=object))
    if (positions < 0).any():
        raise ValueError(f"New Zealand {column} values must resolve to {entity} rows.")
    return positions


def _weighted_tables(
    person: pd.DataFrame, family: pd.DataFrame, household: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    """Derive effective weights for a file load or a run with in-memory inputs."""
    for name, table, required in (
        ("person", person, ("person_id", "person_household_id", "person_family_id")),
        ("family", family, ("family_id",)),
        ("household", household, ("household_id", "household_weight")),
    ):
        for column in required:
            if column not in table:
                raise ValueError(
                    f"New Zealand {name} is missing required column {column!r}."
                )
            if table[column].isna().any():
                raise ValueError(f"New Zealand {column} values must not be null.")
        if not table[f"{name}_id"].is_unique:
            raise ValueError(f"New Zealand {name}_id values must be unique.")

    weights = pd.to_numeric(household["household_weight"], errors="coerce").to_numpy(
        dtype=float, na_value=np.nan
    )
    if not np.isfinite(weights).all():
        raise ValueError("New Zealand household_weight values must be finite.")
    if (weights < 0).any():
        raise ValueError("New Zealand household_weight values must be non-negative.")
    if not (weights > 0).any():
        raise ValueError("New Zealand household_weight must have a positive total.")

    households = _membership(person, household, "household")
    families = _membership(person, family, "family")
    # Select one member's household per family, then check every member.
    family_households = np.full(len(family), -1, dtype=np.intp)
    family_households[families] = households
    if (family_households < 0).any():
        raise ValueError("Each New Zealand family must have at least one person.")
    if not np.array_equal(family_households[families], households):
        raise ValueError("A New Zealand family cannot span multiple households.")
    if "family_household_id" in family:
        stored = family["family_household_id"]
        expected = household["household_id"].to_numpy(dtype=object)[family_households]
        if stored.isna().any() or not np.array_equal(
            stored.to_numpy(dtype=object), expected
        ):
            raise ValueError(
                "New Zealand family_household_id must match family members."
            )

    tables = {"household": household.assign(household_weight=weights)}
    for name, table, positions in (
        ("person", person, households),
        ("family", family, family_households),
    ):
        column = f"{name}_weight"
        derived = weights[positions]
        if column in table and (
            table[column].isna().any()
            or not np.array_equal(table[column].to_numpy(), derived)
        ):
            raise ValueError(
                f"New Zealand {column} must exactly match household_weight."
            )
        tables[name] = table.assign(**{column: derived})
    return tables


class NZYearData(YearData):
    """Weighted entity tables for one New Zealand tax year."""

    person: MicroDataFrame
    family: MicroDataFrame
    household: MicroDataFrame

    @property
    def entity_data(self) -> dict[str, MicroDataFrame]:
        return {
            "person": self.person,
            "family": self.family,
            "household": self.household,
        }

    @classmethod
    def from_tables(cls, tables: dict[str, pd.DataFrame]) -> "NZYearData":
        return cls(
            **{
                name: MicroDataFrame(table, weights=f"{name}_weight")
                for name, table in tables.items()
            }
        )


class MicrocosmNewZealandDataset(Dataset):
    """A Microcosm-NZ input artifact or the in-memory result of a pilot run.

    The dataset year identifies the population vintage. The policy period
    identifies the starting year of the tax law applied by Axiom.
    """

    data: NZYearData | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    policy_period: int | None = None
    source_file_sha256: str | None = None

    def load(self) -> None:
        if self.filepath is None:
            raise ValueError("Cannot load a New Zealand dataset without a filepath.")

        # Hash and read the same bytes even if the source path is replaced.
        digest = sha256()
        with TemporaryDirectory() as directory:
            snapshot = Path(directory) / "input.h5"
            with Path(self.filepath).open("rb") as source, snapshot.open("wb") as dest:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    dest.write(chunk)
            with pd.HDFStore(snapshot, mode="r") as store:
                for key in ("_time_period", "person", "family", "household"):
                    if key not in store:
                        raise ValueError(f"New Zealand dataset is missing {key!r}.")
                period = store["_time_period"]
                if (
                    not isinstance(period, pd.Series)
                    or len(period) != 1
                    or not pd.api.types.is_integer_dtype(period.dtype)
                ):
                    raise ValueError(
                        "New Zealand _time_period must contain one integer."
                    )
                if period.iloc[0] != self.year:
                    raise ValueError(
                        f"New Zealand dataset period mismatch for year {self.year}, "
                        f"got _time_period={period.iloc[0]}."
                    )

                tables = _weighted_tables(
                    _read_table(store, "person"),
                    _read_table(store, "family"),
                    _read_table(store, "household"),
                )

        self.data = NZYearData.from_tables(tables)
        self.source_file_sha256 = digest.hexdigest()

    def save(self) -> None:
        raise NotImplementedError(
            "Microcosm writes the input artifact and pilot runs are recomputed."
        )
