"""New Zealand pilot dataset: Microcosm entity tables with calibrated weights.

The New Zealand layout has three entities (``person``, ``family``,
``household``), mirroring Microcosm's ``NZ_SCHEMA`` and ``NZ_NESTING``. Files
are pandas HDF5 stores with ``person``, ``family``, ``household``, and
``_time_period`` keys. Calibrated weights are stored once, on the ``household``
table; PolicyEngine derives effective ``family_weight`` and ``person_weight``
columns through household membership when loading and running.

If ``family.family_household_id`` is present it must match every member's
``person_household_id``; if absent (the default in ``microcosm-frame``
``NZ_SCHEMA`` frames), each family's household is derived from ``person``
membership and every family must nest in exactly one household. Legacy files
carrying redundant ``person_weight`` or ``family_weight`` columns are accepted
only when every value matches the effective household weight exactly.
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Optional

import numpy as np
import pandas as pd
from microdf import MicroDataFrame
from pydantic import ConfigDict, Field

from policyengine.core import Dataset, YearData


def _validate_unique_id(table_name: str, table: pd.DataFrame, column: str) -> None:
    if table[column].isna().any():
        raise ValueError(f"New Zealand {table_name}.{column} values must not be null.")
    duplicates = table[column].duplicated(keep=False)
    if duplicates.any():
        values = table.loc[duplicates, column].drop_duplicates().tolist()
        raise ValueError(f"New Zealand {column} values must be unique; found {values}.")


def _check_redundant_weight(
    table_name: str,
    table: pd.DataFrame,
    weight_column: str,
    derived: pd.Series,
) -> None:
    if weight_column not in table.columns:
        return
    legacy = pd.to_numeric(table[weight_column], errors="coerce")
    if legacy.isna().any() or not np.array_equal(
        legacy.to_numpy(dtype=float),
        derived.to_numpy(dtype=float),
    ):
        raise ValueError(
            f"Legacy New Zealand {table_name}.{weight_column} values do not "
            "exactly match the effective household_weight values."
        )


def _entities_with_household_weights(
    person: pd.DataFrame,
    family: pd.DataFrame,
    household: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Validate 3-entity NZ membership/nesting and derive family/person weights."""
    for table_name, table, required in (
        ("household", household, "household_id"),
        ("household", household, "household_weight"),
        ("family", family, "family_id"),
        ("person", person, "person_id"),
        ("person", person, "person_household_id"),
        ("person", person, "person_family_id"),
    ):
        if required not in table.columns:
            raise ValueError(
                f"New Zealand {table_name} table is missing required column "
                f"{required!r}."
            )

    _validate_unique_id("household", household, "household_id")
    _validate_unique_id("family", family, "family_id")
    _validate_unique_id("person", person, "person_id")

    hh_weights = pd.to_numeric(household["household_weight"], errors="coerce")
    if (
        hh_weights.isna().any()
        or not np.isfinite(hh_weights.to_numpy(dtype=float)).all()
    ):
        raise ValueError("New Zealand household_weight values must be finite numbers.")
    if (hh_weights.to_numpy(dtype=float) < 0).any():
        raise ValueError("New Zealand household_weight values must be non-negative.")

    weight_by_household = pd.Series(
        hh_weights.to_numpy(dtype=float),
        index=household["household_id"],
    )

    if person["person_household_id"].isna().any():
        raise ValueError(
            "New Zealand person.person_household_id values must not be null."
        )
    person_derived = person["person_household_id"].map(weight_by_household)
    if person_derived.isna().any():
        missing = (
            person.loc[person_derived.isna(), "person_household_id"]
            .drop_duplicates()
            .tolist()
        )
        raise ValueError(
            "New Zealand person_household_id values must resolve to household "
            f"rows; missing {missing}."
        )

    if person["person_family_id"].isna().any():
        raise ValueError("New Zealand person.person_family_id values must not be null.")
    known_families = pd.Index(family["family_id"])
    unknown_family_mask = ~person["person_family_id"].isin(known_families)
    if unknown_family_mask.any():
        missing = (
            person.loc[unknown_family_mask, "person_family_id"]
            .drop_duplicates()
            .tolist()
        )
        raise ValueError(
            "New Zealand person_family_id values must resolve to family rows; "
            f"missing {missing}."
        )

    # Every family must nest inside exactly one household by person membership.
    membership_pairs = pd.DataFrame(
        {
            "family_id": person["person_family_id"].to_numpy(),
            "household_id": person["person_household_id"].to_numpy(),
        }
    ).drop_duplicates()
    spanning = membership_pairs.loc[
        membership_pairs["family_id"].duplicated(keep=False), "family_id"
    ]
    if not spanning.empty:
        bad_families = sorted(spanning.unique().tolist())
        raise ValueError(
            "Every New Zealand family must nest in exactly one household; "
            f"family_id values spanning multiple households: {bad_families}."
        )
    member_hh_by_family = membership_pairs.set_index("family_id")["household_id"]

    if "family_household_id" in family.columns:
        if family["family_household_id"].isna().any():
            raise ValueError(
                "New Zealand family.family_household_id values must not be null."
            )
        family_hh = family["family_household_id"]
        family_derived = family_hh.map(weight_by_household)
        if family_derived.isna().any():
            missing = (
                family.loc[family_derived.isna(), "family_household_id"]
                .drop_duplicates()
                .tolist()
            )
            raise ValueError(
                "New Zealand family_household_id values must resolve to household "
                f"rows; missing {missing}."
            )
        family_hh_by_id = family.set_index("family_id")["family_household_id"]
        person_family_hh = person["person_family_id"].map(family_hh_by_id)
        mismatched_hh = (
            person_family_hh.to_numpy() != person["person_household_id"].to_numpy()
        )
        if mismatched_hh.any():
            bad_ids = person.loc[mismatched_hh, "person_id"].tolist()
            raise ValueError(
                "New Zealand person_family_id must belong to the same household as "
                f"person_household_id; mismatched person_id values: {bad_ids}."
            )
    else:
        family_hh = family["family_id"].map(member_hh_by_family)
        if family_hh.isna().any():
            empty = family.loc[family_hh.isna(), "family_id"].tolist()
            raise ValueError(
                "New Zealand family rows without family_household_id must have "
                f"at least one member in person to derive weights; empty "
                f"family_id values: {empty}."
            )
        family_derived = family_hh.map(weight_by_household)

    _check_redundant_weight("family", family, "family_weight", family_derived)
    _check_redundant_weight("person", person, "person_weight", person_derived)

    household_out = household.copy()
    household_out["household_weight"] = hh_weights.to_numpy(dtype=float, copy=True)
    family_out = family.copy()
    family_out["family_weight"] = family_derived.to_numpy(dtype=float, copy=True)
    person_out = person.copy()
    person_out["person_weight"] = person_derived.to_numpy(dtype=float, copy=True)
    return person_out, family_out, household_out


class NZYearData(YearData):
    """Entity-level data for a single New Zealand tax year."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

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


class MicrocosmNewZealandDataset(Dataset):
    """New Zealand pilot dataset loaded from a Microcosm-NZ HDF5 artifact.

    ``year`` identifies the input dataset tax-year end year (for example,
    ``2027`` for TY2026-27: 1 April 2026 to 31 March 2027). ``policy_period``
    is set on derived outputs and identifies the tax-year end year executed
    by Axiom.
    """

    data: Optional[NZYearData] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    policy_period: Optional[int] = None

    _TIME_PERIOD_KEY: ClassVar[str] = "_time_period"
    _METADATA_ATTRIBUTE: ClassVar[str] = "policyengine_metadata_json"
    _POLICY_PERIOD_ATTRIBUTE: ClassVar[str] = "policyengine_policy_period"

    def load(self) -> None:
        if self.filepath is None:
            raise ValueError(
                "Cannot load a New Zealand pilot dataset without a filepath."
            )
        with pd.HDFStore(self.filepath, mode="r") as store:
            person = store["person"]
            family = store["family"]
            household = store["household"]
            if f"/{self._TIME_PERIOD_KEY}" in store.keys():
                stored_year = int(store[self._TIME_PERIOD_KEY].iloc[0])
                if stored_year != self.year:
                    raise ValueError(
                        "New Zealand dataset period mismatch: "
                        f"constructor year={self.year}, HDF5 "
                        f"{self._TIME_PERIOD_KEY}={stored_year}."
                    )
                attributes = store.get_storer(self._TIME_PERIOD_KEY).attrs
                metadata_json = getattr(attributes, self._METADATA_ATTRIBUTE, None)
                if metadata_json is not None:
                    stored_metadata = json.loads(str(metadata_json))
                    if self.metadata and self.metadata != stored_metadata:
                        raise ValueError(
                            "New Zealand dataset metadata differs from the "
                            "metadata stored in its HDF5 artifact."
                        )
                    self.metadata = stored_metadata
                stored_policy_period = getattr(
                    attributes, self._POLICY_PERIOD_ATTRIBUTE, None
                )
                if stored_policy_period is not None:
                    stored_policy_period = int(stored_policy_period)
                    if (
                        self.policy_period is not None
                        and self.policy_period != stored_policy_period
                    ):
                        raise ValueError(
                            "New Zealand dataset policy-period mismatch: "
                            f"constructor policy_period={self.policy_period}, "
                            f"HDF5 policy period={stored_policy_period}."
                        )
                    self.policy_period = stored_policy_period

        person, family, household = _entities_with_household_weights(
            person, family, household
        )
        self.data = NZYearData(
            person=MicroDataFrame(person, weights="person_weight"),
            family=MicroDataFrame(family, weights="family_weight"),
            household=MicroDataFrame(household, weights="household_weight"),
        )

    def save(self) -> None:
        if self.data is None:
            raise ValueError("No data to save.")
        if self.filepath is None:
            raise ValueError(
                "Cannot save a New Zealand pilot dataset without a filepath."
            )
        metadata_json = json.dumps(
            self.metadata,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        person, family, household = _entities_with_household_weights(
            pd.DataFrame(self.data.person),
            pd.DataFrame(self.data.family),
            pd.DataFrame(self.data.household),
        )
        filepath = Path(self.filepath)
        filepath.parent.mkdir(parents=True, exist_ok=True)
        with pd.HDFStore(filepath, mode="w") as store:
            # Microcosm stores explicit calibrated weights on households only;
            # family and person weights are derived from households on load.
            store["person"] = person.drop(columns=["person_weight"])
            store["family"] = family.drop(columns=["family_weight"])
            store["household"] = household
            store.put(
                self._TIME_PERIOD_KEY,
                pd.Series([self.year]),
                format="table",
            )
            attributes = store.get_storer(self._TIME_PERIOD_KEY).attrs
            setattr(attributes, self._METADATA_ATTRIBUTE, metadata_json)
            if self.policy_period is not None:
                setattr(
                    attributes,
                    self._POLICY_PERIOD_ATTRIBUTE,
                    int(self.policy_period),
                )
