"""New Zealand pilot dataset: Microcosm entity tables with calibrated weights.

The New Zealand layout has three entities (``person``, ``family``,
``household``), mirroring Microcosm's ``NZ_SCHEMA`` and ``NZ_NESTING``. Files
are pandas HDF5 stores with ``person``, ``family``, ``household``, and
``_time_period`` keys. Calibrated weights are stored once, on the ``household``
table; PolicyEngine derives effective ``family_weight`` and ``person_weight``
columns through household membership when loading and running.

If ``family.family_household_id`` is present it must match every member's
``person_household_id``; if absent (allowed by ``microcosm-frame``
``NZ_SCHEMA`` frames), each family's household is derived from ``person``
membership and every family must nest in exactly one household. Every
household and family must contain at least one person, group IDs must be
strictly increasing, structural and non-structural columns must belong to their
owning entity, and total household weight must be strictly positive. Legacy
files carrying redundant ``person_weight`` or ``family_weight`` columns are
accepted only when every value matches the effective household weight exactly.
"""

import datetime
import json
import os
import re
import tempfile
import warnings
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any, ClassVar, Literal, Optional

import numpy as np
import pandas as pd
from microdf import MicroDataFrame
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_serializer,
)

from policyengine.core import Dataset, YearData

_PYTABLES_FRAME_TABLE_CODEC_ATTR = "_microcosm_frame_table_codec"
_PYTABLES_FRAME_TABLE_CODEC_VERSION = 1
_PYTABLES_CATEGORICAL_CODEC_ATTR = "_policyengine_nz_categorical_codec"
_KNOWN_TOP_GROUPS: frozenset[str] = frozenset(
    {"person", "family", "household", "_time_period"}
)
_PANDAS_GROUP_ATTRS_TABLE: frozenset[str] = frozenset(
    {
        "data_col_nan_rep",
        "data_columns",
        "encoding",
        "errors",
        "index_cols",
        "info",
        "levels",
        "mi_level_nan_rep",
        "nan_rep",
        "non_index_axes",
        "pandas_type",
        "pandas_version",
        "table_type",
        "values_cols",
    }
)
_PANDAS_GROUP_ATTRS_FIXED: frozenset[str] = frozenset(
    {
        "axis0_nlevels",
        "axis1_nlevels",
        "encoding",
        "errors",
        "freq",
        "index_variety",
        "name",
        "nan_rep",
        "nblocks",
        "ndim",
        "ordered",
        "pandas_type",
        "pandas_version",
        "transposed",
        "tz",
    }
)
_PANDAS_LEAF_ATTRS: frozenset[str] = frozenset(
    {
        "dtype",
        "freq",
        "index_kind",
        "kind",
        "name",
        "nan_rep",
        "ordered",
        "transposed",
        "tz",
        "value_type",
        "values_dtype",
        "values_kind",
        "values_meta",
    }
)
_PANDAS_VARIETY_ATTR_RE = re.compile(
    r"^(?:axis\d+(?:_(?:level|label)\d+)?|block\d+_items)_variety$"
)
_PANDAS_TABLE_BLOCK_ATTR_RE = re.compile(
    r"^values_block_\d+_(?:dtype|kind|meta|nan_rep)$"
)
_MANAGED_TABLE_ATTRS: frozenset[str] = frozenset(
    {
        _PYTABLES_FRAME_TABLE_CODEC_ATTR,
        _PYTABLES_CATEGORICAL_CODEC_ATTR,
    }
)
_MANAGED_PERIOD_ATTRS: frozenset[str] = frozenset(
    {
        "policyengine_metadata_json",
        "policyengine_policy_period",
        "policyengine_is_output_dataset",
    }
)
_STRUCTURAL_OWNER: dict[str, str] = {
    "person_id": "person",
    "person_household_id": "person",
    "person_family_id": "person",
    "person_weight": "person",
    "family_id": "family",
    "family_household_id": "family",
    "family_weight": "family",
    "household_id": "household",
    "household_weight": "household",
}
_SCALAR_NUMPY_TYPES = (
    np.bool_,
    np.integer,
    np.floating,
    np.str_,
    np.datetime64,
    np.timedelta64,
)
_SCALAR_CELL_TYPES = (
    bool,
    int,
    float,
    str,
    Decimal,
    datetime.date,
    datetime.datetime,
    pd.Timestamp,
    pd.Timedelta,
    *_SCALAR_NUMPY_TYPES,
)


def _deep_merge_exclude(first: Any, second: Any) -> Any:
    """Recursively combine two Pydantic ``exclude`` filter specifications."""
    if first is True or second is True:
        return True
    if first is None or first is False:
        return second
    if second is None or second is False:
        return first
    if isinstance(first, AbstractSet) and isinstance(second, AbstractSet):
        return set(first) | set(second)
    if isinstance(first, AbstractSet):
        first_map: dict[Any, Any] = {k: True for k in first}
    elif isinstance(first, Mapping):
        first_map = dict(first)
    else:
        return second
    if isinstance(second, AbstractSet):
        second_map: dict[Any, Any] = {k: True for k in second}
    elif isinstance(second, Mapping):
        second_map = dict(second)
    else:
        return second
    merged = dict(first_map)
    for key, val in second_map.items():
        merged[key] = _deep_merge_exclude(merged[key], val) if key in merged else val
    return merged


def _sha256_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _resolve_nested_serialization_filters(
    include_spec: Any, exclude_spec: Any, field_name: str
) -> tuple[bool, Any, Any]:
    """Evaluate Pydantic ``include`` and ``exclude`` filters (including
    ``__all__`` wildcards and ``set``/``frozenset``/``dict`` forms) for one field,
    matching native pydantic-core composition rules.
    """
    sub_include: Any = None
    if include_spec is not None:
        if isinstance(include_spec, AbstractSet):
            if field_name not in include_spec and "__all__" not in include_spec:
                return False, None, None
        elif isinstance(include_spec, Mapping):
            has_field = field_name in include_spec
            has_all = "__all__" in include_spec
            if not has_field and not has_all:
                return False, None, None
            if has_field and has_all:
                field_inc = include_spec[field_name]
                all_inc = include_spec["__all__"]
                if field_inc is False:
                    return False, None, None
                if field_inc is True:
                    sub_include = None
                elif all_inc is True or all_inc is False:
                    sub_include = field_inc
                else:
                    # Both __all__ and field_name specify nested sub-filters: union them.
                    sub_include = _deep_merge_exclude(all_inc, field_inc)
            elif has_field:
                chosen = include_spec[field_name]
                if chosen is False:
                    return False, None, None
                if chosen is not True:
                    sub_include = chosen
            else:
                chosen = include_spec["__all__"]
                if chosen is False:
                    return False, None, None
                if chosen is not True:
                    sub_include = chosen

    sub_exclude: Any = None
    if exclude_spec is not None:
        if isinstance(exclude_spec, AbstractSet):
            if field_name in exclude_spec or "__all__" in exclude_spec:
                return False, None, None
        elif isinstance(exclude_spec, Mapping):
            has_field = field_name in exclude_spec
            has_all = "__all__" in exclude_spec
            if has_field and has_all:
                field_exc = exclude_spec[field_name]
                all_exc = exclude_spec["__all__"]
                if field_exc is True:
                    return False, None, None
                if all_exc is True:
                    # Explicit narrower field filter overrides wildcard __all__=True.
                    if field_exc is not False and field_exc is not None:
                        sub_exclude = field_exc
                else:
                    merged = _deep_merge_exclude(all_exc, field_exc)
                    if merged is True:
                        return False, None, None
                    if merged is not None and merged is not False:
                        sub_exclude = merged
            elif has_field:
                chosen_exc = exclude_spec[field_name]
                if chosen_exc is True:
                    return False, None, None
                if chosen_exc is not None and chosen_exc is not False:
                    sub_exclude = chosen_exc
            elif has_all:
                chosen_exc = exclude_spec["__all__"]
                if chosen_exc is True:
                    return False, None, None
                if chosen_exc is not None and chosen_exc is not False:
                    sub_exclude = chosen_exc

    return True, sub_include, sub_exclude


def _is_pandas_group_attr(name: str, pandas_type: Optional[str]) -> bool:
    if _PANDAS_VARIETY_ATTR_RE.match(name):
        return True
    if pandas_type in {"frame_table", "series_table"}:
        return name in _PANDAS_GROUP_ATTRS_TABLE
    if pandas_type in {"frame", "series"}:
        return name in _PANDAS_GROUP_ATTRS_FIXED
    return name in _PANDAS_GROUP_ATTRS_TABLE or name in _PANDAS_GROUP_ATTRS_FIXED


def _table_column_leaf_attrs(leaf_node: Any) -> frozenset[str]:
    col_names = list(getattr(leaf_node, "colnames", ()))
    allowed: set[str] = set(_PANDAS_LEAF_ATTRS)
    for col in col_names:
        for suffix in ("_dtype", "_kind", "_meta", "_nan_rep"):
            allowed.add(f"{col}{suffix}")
    return frozenset(allowed)


def _inspect_unmanaged_hdf5_content(store: pd.HDFStore) -> dict[str, list[str]]:
    """Inspect the full underlying PyTables HDF5 tree strictly against pandas'
    actual storer type, node class, declared block/level counts, and categorical
    column roster.
    """
    unmanaged: dict[str, list[str]] = {}
    handle = getattr(store, "_handle", None)
    if handle is None:
        return unmanaged

    top_info: dict[str, dict[str, Any]] = {}
    extra_nodes: list[str] = []

    for node in handle.walk_nodes("/"):
        pathname: str = node._v_pathname
        if pathname == "/":
            root_attrs = sorted(getattr(node._v_attrs, "_v_attrnamesuser", ()))
            if root_attrs:
                unmanaged["root_attrs"] = root_attrs
            continue
        parts = [p for p in pathname.split("/") if p]
        top = parts[0]
        if top not in _KNOWN_TOP_GROUPS:
            if len(parts) == 1:
                extra_nodes.append(pathname)
            continue
        if len(parts) == 1:
            attrs = node._v_attrs
            user_attrs = sorted(getattr(attrs, "_v_attrnamesuser", ()))
            top_class = getattr(attrs, "CLASS", "")
            if isinstance(top_class, bytes):
                top_class = top_class.decode("utf-8", errors="ignore")
            pandas_type = getattr(attrs, "pandas_type", None)
            if isinstance(pandas_type, bytes):
                pandas_type = pandas_type.decode("utf-8", errors="ignore")
            if top_class != "GROUP" or pandas_type not in {
                "frame",
                "series",
                "frame_table",
                "series_table",
            }:
                extra_nodes.append(pathname)
                continue
            nblocks = getattr(attrs, "nblocks", None)
            axis0_nlevels = getattr(attrs, "axis0_nlevels", None)
            axis1_nlevels = getattr(attrs, "axis1_nlevels", None)
            cat_colnames: set[str] = set()
            if pandas_type in {"frame_table", "series_table"}:
                try:
                    tbl = handle.get_node(f"/{top}/table")
                    tbl_attrs = tbl._v_attrs
                    for col in getattr(tbl, "colnames", ()):
                        meta = getattr(tbl_attrs, f"{col}_meta", None)
                        if isinstance(meta, bytes):
                            meta = meta.decode("utf-8", errors="ignore")
                        if meta == "category":
                            cat_colnames.add(col)
                except Exception:
                    cat_colnames = set()
            top_info[top] = {
                "pandas_type": pandas_type,
                "nblocks": int(nblocks) if nblocks is not None else 0,
                "axis0_nlevels": int(axis0_nlevels) if axis0_nlevels is not None else 0,
                "axis1_nlevels": int(axis1_nlevels) if axis1_nlevels is not None else 0,
                "cat_colnames": cat_colnames,
            }
            managed = (
                _MANAGED_PERIOD_ATTRS if top == "_time_period" else _MANAGED_TABLE_ATTRS
            )
            extra = [
                a
                for a in user_attrs
                if a not in managed and not _is_pandas_group_attr(a, pandas_type)
            ]
            if extra:
                unmanaged[f"attrs:{pathname}"] = extra

    for node in handle.walk_nodes("/"):
        pathname = node._v_pathname
        parts = [p for p in pathname.split("/") if p]
        if len(parts) < 2 or parts[0] not in _KNOWN_TOP_GROUPS:
            continue
        top = parts[0]
        info = top_info.get(top, {})
        parent_type = info.get("pandas_type")
        nblocks = info.get("nblocks", 0)
        axis0_nlevels = info.get("axis0_nlevels", 0)
        axis1_nlevels = info.get("axis1_nlevels", 0)
        cat_colnames = info.get("cat_colnames", set())
        user_attrs = sorted(getattr(node._v_attrs, "_v_attrnamesuser", ()))
        node_class = getattr(node._v_attrs, "CLASS", "")
        if isinstance(node_class, bytes):
            node_class = node_class.decode("utf-8", errors="ignore")

        is_valid_descendant = False
        allowed_attrs: frozenset[str] = _PANDAS_LEAF_ATTRS
        allow_block_attr_re = False

        if parent_type == "frame":
            valid_children: set[str] = set()
            for idx in range(nblocks):
                valid_children.add(f"block{idx}_items")
                valid_children.add(f"block{idx}_values")
            if axis0_nlevels > 0:
                for idx in range(axis0_nlevels):
                    valid_children.add(f"axis0_level{idx}")
                    valid_children.add(f"axis0_label{idx}")
            else:
                valid_children.add("axis0")
            if axis1_nlevels > 0:
                for idx in range(axis1_nlevels):
                    valid_children.add(f"axis1_level{idx}")
                    valid_children.add(f"axis1_label{idx}")
            else:
                valid_children.add("axis1")
            if len(parts) == 2 and parts[1] in valid_children and node_class != "GROUP":
                is_valid_descendant = True
        elif parent_type == "series":
            if (
                len(parts) == 2
                and parts[1] in {"index", "values"}
                and node_class != "GROUP"
            ):
                is_valid_descendant = True
        elif parent_type in {"frame_table", "series_table"}:
            if len(parts) == 2 and parts[1] == "table" and node_class == "TABLE":
                is_valid_descendant = True
                allowed_attrs = _table_column_leaf_attrs(node)
                allow_block_attr_re = True
            elif len(parts) >= 2 and parts[1] == "meta" and cat_colnames:
                # Pandas PyTables categorical metadata lives at
                # /<entity>/meta/<cat_col>/meta/table strictly for categorical columns.
                if len(parts) == 2 and node_class == "GROUP":
                    is_valid_descendant = True
                    allowed_attrs = frozenset()
                elif (
                    len(parts) == 3
                    and parts[2] in cat_colnames
                    and node_class == "GROUP"
                ):
                    is_valid_descendant = True
                    allowed_attrs = frozenset()
                elif (
                    len(parts) == 4
                    and parts[2] in cat_colnames
                    and parts[3] == "meta"
                    and node_class == "GROUP"
                ):
                    is_valid_descendant = True
                    allowed_attrs = _PANDAS_GROUP_ATTRS_TABLE
                elif (
                    len(parts) == 5
                    and parts[2] in cat_colnames
                    and parts[3] == "meta"
                    and parts[4] == "table"
                    and node_class == "TABLE"
                ):
                    is_valid_descendant = True
                    allowed_attrs = _table_column_leaf_attrs(node)
                    allow_block_attr_re = True

        if not is_valid_descendant:
            extra_nodes.append(pathname)
            continue

        exact_level_name_attr: Optional[str] = None
        if parent_type == "frame" and len(parts) == 2:
            if parts[1].startswith("axis0_level"):
                level_name = getattr(node._v_attrs, "name", None)
                if level_name is not None:
                    exact_level_name_attr = f"axis0_name{level_name}"
            elif parts[1].startswith("axis1_level"):
                level_name = getattr(node._v_attrs, "name", None)
                if level_name is not None:
                    exact_level_name_attr = f"axis1_name{level_name}"

        extra = [
            a
            for a in user_attrs
            if a not in allowed_attrs
            and a != exact_level_name_attr
            and not (allow_block_attr_re and _PANDAS_TABLE_BLOCK_ATTR_RE.match(a))
        ]
        if extra:
            unmanaged[f"attrs:{pathname}"] = extra

    if extra_nodes:
        unmanaged["extra_nodes"] = sorted(extra_nodes)
    return unmanaged


def _validate_column_labels(table: pd.DataFrame, table_name: str) -> None:
    seen: set[str] = set()
    for col in table.columns:
        if not isinstance(col, str) or not col:
            raise ValueError(
                f"New Zealand {table_name} column labels must be non-empty strings, "
                f"got {col!r} ({type(col).__name__})."
            )
        if col in seen:
            raise ValueError(
                f"New Zealand {table_name} table has duplicate column label {col!r}."
            )
        seen.add(col)


def _validate_unique_id(table_name: str, table: pd.DataFrame, column: str) -> None:
    if table[column].isna().any():
        raise ValueError(f"New Zealand {table_name}.{column} values must not be null.")
    duplicates = table[column].duplicated(keep=False)
    if duplicates.any():
        values = table.loc[duplicates, column].drop_duplicates().tolist()
        raise ValueError(f"New Zealand {column} values must be unique; found {values}.")


def _validate_sorted_group_id(
    table_name: str, table: pd.DataFrame, column: str
) -> None:
    if not table[column].is_monotonic_increasing:
        raise ValueError(
            f"New Zealand {table_name}.{column} values must be strictly increasing "
            "to match the Microcosm Frame contract."
        )


def _validate_unique_column_ownership(
    person: pd.DataFrame,
    family: pd.DataFrame,
    household: pd.DataFrame,
) -> None:
    """Reject columns duplicated across entities or structural columns on the wrong entity."""
    owners: dict[str, str] = {}
    for entity_name, table in (
        ("person", person),
        ("family", family),
        ("household", household),
    ):
        _validate_column_labels(table, entity_name)
        for col in table.columns:
            expected_owner = _STRUCTURAL_OWNER.get(col)
            if expected_owner is not None and expected_owner != entity_name:
                raise ValueError(
                    f"New Zealand structural column {col!r} belongs on entity "
                    f"{expected_owner!r}, not {entity_name!r}."
                )
            if col in owners:
                raise ValueError(
                    f"New Zealand column {col!r} appears on multiple entities "
                    f"({owners[col]!r} and {entity_name!r}); Microcosm Frame "
                    "requires unique column ownership."
                )
            owners[col] = entity_name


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
    _validate_unique_column_ownership(person, family, household)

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
    _validate_sorted_group_id("household", household, "household_id")
    _validate_sorted_group_id("family", family, "family_id")

    hh_weights = pd.to_numeric(household["household_weight"], errors="coerce")
    hh_weight_values = hh_weights.to_numpy(dtype=float)
    if hh_weights.isna().any() or not np.isfinite(hh_weight_values).all():
        raise ValueError("New Zealand household_weight values must be finite numbers.")
    if (hh_weight_values < 0).any():
        raise ValueError("New Zealand household_weight values must be non-negative.")
    if len(hh_weight_values) == 0 or float(hh_weight_values.sum()) <= 0.0:
        raise ValueError(
            "New Zealand household_weight values must have a strictly positive sum."
        )

    weight_by_household = pd.Series(
        hh_weight_values,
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

    populated_households = pd.Index(person["person_household_id"].unique())
    empty_households = household.loc[
        ~household["household_id"].isin(populated_households), "household_id"
    ].tolist()
    if empty_households:
        raise ValueError(
            "Every New Zealand household must have at least one person member; "
            f"empty household_id values: {empty_households}."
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

    populated_families = pd.Index(person["person_family_id"].unique())
    empty_families = family.loc[
        ~family["family_id"].isin(populated_families), "family_id"
    ].tolist()
    if empty_families:
        raise ValueError(
            "Every New Zealand family must have at least one person member; "
            f"empty family_id values: {empty_families}."
        )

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
        family_derived = family_hh.map(weight_by_household)

    _check_redundant_weight("family", family, "family_weight", family_derived)
    _check_redundant_weight("person", person, "person_weight", person_derived)

    household_out = household.copy()
    household_out["household_weight"] = hh_weight_values.copy()
    family_out = family.copy()
    family_out["family_weight"] = family_derived.to_numpy(dtype=float, copy=True)
    person_out = person.copy()
    person_out["person_weight"] = person_derived.to_numpy(dtype=float, copy=True)
    return person_out, family_out, household_out


def _is_decimal_object_series(series: pd.Series) -> bool:
    if series.dtype != object:
        return False
    non_null = [v for v in series.to_numpy(dtype=object) if not _is_missing_scalar(v)]
    if not non_null:
        return False
    has_decimal = any(isinstance(v, Decimal) for v in non_null)
    if not has_decimal:
        return False
    if not all(isinstance(v, Decimal) for v in non_null):
        raise ValueError(
            f"New Zealand column {series.name!r} mixes Decimal and non-Decimal values."
        )
    return True


def _is_missing_scalar(value: Any) -> bool:
    if value is None or value is pd.NA or value is pd.NaT:
        return True
    if isinstance(value, (float, np.floating)):
        return bool(np.isnan(value))
    if isinstance(value, np.datetime64):
        return bool(np.isnat(value))
    return False


def _assert_scalar_object_series(series: pd.Series, label: str) -> None:
    """Reject nested containers (dicts/lists/tuples/sets) in entity columns so
    serialization and provenance hashing remain unambiguous.
    """
    if series.dtype != object:
        return
    for val in series.to_numpy(dtype=object):
        if _is_missing_scalar(val):
            continue
        if not isinstance(val, _SCALAR_CELL_TYPES):
            raise ValueError(
                f"New Zealand column {label!r} contains unsupported non-scalar value "
                f"of type {type(val).__name__}; only scalar values are supported."
            )


def _validate_json_scalar_categories(categories: list[Any], label: str) -> list[Any]:
    normalized: list[Any] = []
    for raw in categories:
        if isinstance(raw, (np.datetime64, np.timedelta64, pd.Timestamp, pd.Timedelta)):
            raise ValueError(
                f"New Zealand categorical {label!r} contains unsupported temporal "
                f"category {raw!r} ({type(raw).__name__})."
            )
        if isinstance(raw, (np.bool_, np.integer, np.floating, np.str_)):
            val: Any = raw.item()
        else:
            val = raw
        if not isinstance(val, (str, int, float, bool)):
            raise ValueError(
                f"New Zealand categorical {label!r} contains unsupported category "
                f"{val!r} ({type(val).__name__}); only JSON scalar categories are supported."
            )
        if isinstance(val, float) and not np.isfinite(val):
            raise ValueError(
                f"New Zealand categorical {label!r} contains non-finite category {val!r}."
            )
        normalized.append(val)
    return normalized


def _typed_scalar_key(val: Any) -> tuple[type, Any]:
    if isinstance(val, np.generic):
        val = val.item()
    if isinstance(val, bool):
        return (bool, val)
    if isinstance(val, int):
        return (int, val)
    if isinstance(val, float):
        return (float, val)
    return (type(val), val)


def _build_validated_categorical(
    values: Any, categories: list[Any], *, ordered: bool, label: str
) -> pd.Categorical:
    """Construct ``pd.Categorical`` via explicit integer codes so mixed-type
    categories (e.g. ``[9007199254740993, 0.1]``) never silently coerce to
    float64 and stale/type-mismatched metadata always fails closed.
    """
    key_to_code: dict[tuple[type, Any], int] = {}
    for idx, cat_val in enumerate(categories):
        key = _typed_scalar_key(cat_val)
        if key in key_to_code:
            raise ValueError(
                f"New Zealand categorical {label!r} contains duplicate category {cat_val!r}."
            )
        key_to_code[key] = idx

    raw_list = list(values)
    codes: list[int] = []
    expected_keys: list[Optional[tuple[type, Any]]] = []
    for raw in raw_list:
        if _is_missing_scalar(raw):
            codes.append(-1)
            expected_keys.append(None)
            continue
        key = _typed_scalar_key(raw)
        if key not in key_to_code:
            raise ValueError(
                f"New Zealand categorical {label!r} contains value {raw!r} "
                f"({type(raw).__name__}) absent from declared categories {categories!r}."
            )
        codes.append(key_to_code[key])
        expected_keys.append(key)

    cat_types = {type(c) for c in categories}
    if len(cat_types) > 1:
        cat_index = pd.Index(categories, dtype=object)
    else:
        cat_index = pd.Index(categories)
    cat = pd.Categorical.from_codes(codes, categories=cat_index, ordered=ordered)

    for orig_cat, actual_cat in zip(categories, cat.categories.tolist()):
        if _typed_scalar_key(actual_cat) != _typed_scalar_key(orig_cat):
            raise ValueError(
                f"New Zealand categorical {label!r} altered category {orig_cat!r} "
                f"to {actual_cat!r} during reconstruction."
            )
    for idx, expected_key in enumerate(expected_keys):
        actual = cat[idx]
        if expected_key is None:
            if not _is_missing_scalar(actual):
                raise ValueError(
                    f"New Zealand categorical {label!r} turned null into {actual!r}."
                )
        elif _is_missing_scalar(actual) or _typed_scalar_key(actual) != expected_key:
            raise ValueError(
                f"New Zealand categorical {label!r} altered value {raw_list[idx]!r} "
                f"to {actual!r} under categories {categories!r}."
            )
    return cat


def _validate_nullable_bool_codec(
    raw_codec: Any, key: str, columns: pd.Index
) -> tuple[str, ...]:
    try:
        codec = json.loads(str(raw_codec))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"New Zealand table {key!r} has malformed nullable-boolean codec metadata."
        ) from exc
    expected_fields = {"codec_version", "nullable_boolean_columns"}
    if not isinstance(codec, dict) or set(codec) != expected_fields:
        raise ValueError(
            f"New Zealand table {key!r} nullable-boolean codec must contain "
            f"exactly {sorted(expected_fields)!r}."
        )
    if (
        type(codec["codec_version"]) is not int
        or codec["codec_version"] != _PYTABLES_FRAME_TABLE_CODEC_VERSION
    ):
        raise ValueError(
            f"New Zealand table {key!r} has unsupported nullable-boolean codec "
            f"version {codec['codec_version']!r}."
        )
    col_list = codec["nullable_boolean_columns"]
    if (
        not isinstance(col_list, list)
        or not col_list
        or any(not isinstance(c, str) or not c for c in col_list)
        or len(col_list) != len(set(col_list))
    ):
        raise ValueError(
            f"New Zealand table {key!r} has invalid nullable-boolean column metadata."
        )
    missing_cols = sorted(set(col_list) - set(columns))
    if missing_cols:
        raise ValueError(
            f"New Zealand table {key!r} nullable-boolean codec names absent "
            f"column(s): {missing_cols!r}."
        )
    return tuple(col_list)


def _restore_strict_nullable_boolean(
    series: pd.Series, *, key: str, column: str
) -> pd.Series:
    restored: list[Any] = []
    for value in series.to_numpy(dtype=object):
        if _is_missing_scalar(value):
            restored.append(pd.NA)
        elif isinstance(value, (bool, np.bool_)):
            restored.append(bool(value))
        else:
            raise ValueError(
                f"New Zealand table {key!r} nullable-boolean column {column!r} "
                f"contains non-boolean value {value!r}."
            )
    return pd.Series(restored, index=series.index, name=series.name, dtype="boolean")


def _put_nz_hdf_table(store: pd.HDFStore, key: str, table: pd.DataFrame) -> None:
    """Write an entity table in collision-free fixed HDF5 format."""
    _validate_column_labels(table, key)
    columns_out: dict[str, Any] = {}
    missing_bool_columns: list[str] = []
    categorical_specs: dict[str, dict[str, Any]] = {}

    for column in table.columns:
        series = table[column]
        if isinstance(series.dtype, pd.BooleanDtype):
            mask = series.isna().to_numpy(dtype=np.bool_, copy=False)
            values = series.to_numpy(dtype=np.bool_, na_value=False, copy=False)
            if mask.any():
                obj = values.astype(object)
                obj[mask] = pd.NA
                columns_out[column] = pd.Series(
                    obj,
                    index=series.index,
                    name=series.name,
                    dtype=object,
                    copy=False,
                )
                missing_bool_columns.append(column)
            else:
                columns_out[column] = pd.Series(
                    values,
                    index=series.index,
                    name=series.name,
                    dtype=np.bool_,
                    copy=False,
                )
        elif isinstance(series.dtype, pd.CategoricalDtype):
            categories = _validate_json_scalar_categories(
                series.cat.categories.tolist(), column
            )
            categorical_specs[column] = {
                "categories": categories,
                "ordered": bool(series.cat.ordered),
            }
            columns_out[column] = series.astype(object)
        else:
            _assert_scalar_object_series(series, f"{key}.{column}")
            _is_decimal_object_series(series)
            columns_out[column] = series

    materialized = pd.DataFrame(columns_out, index=table.index)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", pd.errors.PerformanceWarning)
        store.put(key, materialized, format="fixed")

    attrs = store.get_storer(key).attrs
    if missing_bool_columns:
        setattr(
            attrs,
            _PYTABLES_FRAME_TABLE_CODEC_ATTR,
            json.dumps(
                {
                    "codec_version": _PYTABLES_FRAME_TABLE_CODEC_VERSION,
                    "nullable_boolean_columns": missing_bool_columns,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
    if categorical_specs:
        setattr(
            attrs,
            _PYTABLES_CATEGORICAL_CODEC_ATTR,
            json.dumps(categorical_specs, sort_keys=True, separators=(",", ":")),
        )


def _read_nz_hdf_table(store: pd.HDFStore, key: str) -> pd.DataFrame:
    """Read an entity table from HDF5 and restore nullable-boolean and categorical
    codecs strictly.
    """
    table = store[key]
    attrs = store.get_storer(key).attrs
    raw_bool_codec = getattr(attrs, _PYTABLES_FRAME_TABLE_CODEC_ATTR, None)
    raw_cat_codec = getattr(attrs, _PYTABLES_CATEGORICAL_CODEC_ATTR, None)
    if raw_bool_codec is None and raw_cat_codec is None:
        return table

    columns_out: dict[Any, Any] = {col: table[col] for col in table.columns}
    if raw_bool_codec is not None:
        bool_cols = _validate_nullable_bool_codec(raw_bool_codec, key, table.columns)
        for column in bool_cols:
            columns_out[column] = _restore_strict_nullable_boolean(
                columns_out[column], key=key, column=column
            )
    if raw_cat_codec is not None:
        cat_specs = json.loads(str(raw_cat_codec))
        if not isinstance(cat_specs, dict):
            raise ValueError(
                f"New Zealand table {key!r} has malformed categorical codec metadata."
            )
        for column, spec in cat_specs.items():
            if column not in columns_out:
                raise ValueError(
                    f"New Zealand table {key!r} categorical codec names "
                    f"absent column {column!r}."
                )
            categories = _validate_json_scalar_categories(
                spec["categories"], f"{key}.{column}"
            )
            columns_out[column] = _build_validated_categorical(
                columns_out[column].to_numpy(dtype=object),
                categories,
                ordered=bool(spec["ordered"]),
                label=f"{key}.{column}",
            )
    return pd.DataFrame(columns_out, index=table.index)


def _parse_single_integer_period(series: Any, key: str) -> int:
    """Parse ``_time_period`` strictly as a single-element integer Series."""
    if not isinstance(series, pd.Series):
        raise ValueError(
            f"New Zealand HDF5 {key!r} must be a single-element integer Series, "
            f"got {type(series).__name__}."
        )
    if len(series) != 1:
        raise ValueError(
            f"New Zealand HDF5 {key!r} must contain exactly one period value, "
            f"found {len(series)}."
        )
    if not pd.api.types.is_integer_dtype(series.dtype):
        raise ValueError(
            f"New Zealand HDF5 {key!r} must have an integer dtype, "
            f"got {series.dtype!s}."
        )
    raw = series.iloc[0]
    if _is_missing_scalar(raw) or isinstance(raw, (bool, np.bool_)):
        raise ValueError(f"New Zealand HDF5 {key!r} must be an integer, got {raw!r}.")
    return int(raw)


def _canonical_json_scalar(value: Any, *, label: str = "cell") -> Any:
    if _is_missing_scalar(value):
        return None
    if not isinstance(value, _SCALAR_CELL_TYPES):
        raise ValueError(
            f"New Zealand {label!r} contains unsupported non-scalar value of type "
            f"{type(value).__name__}; only scalar values are supported."
        )
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        if np.isposinf(fval):
            return {"__nonfinite__": "inf"}
        if np.isneginf(fval):
            return {"__nonfinite__": "-inf"}
        return fval
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, np.datetime64):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, pd.Timedelta):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, np.generic):
        return value.item()
    return value


def _extract_reusable_tz_name(tz: Any) -> Optional[str]:
    if tz is None:
        return None
    key = getattr(tz, "key", None) or getattr(tz, "zone", None)
    if isinstance(key, str) and key:
        return key
    filename = getattr(tz, "_filename", None)
    if isinstance(filename, str) and "zoneinfo/" in filename:
        candidate = filename.split("zoneinfo/", 1)[1]
        if candidate:
            return candidate
    text = str(tz)
    if text in {"UTC", "utc"}:
        return "UTC"
    # Verify any remaining timezone string can actually be resolved by pandas.
    try:
        pd.Timestamp("2026-01-01", tz=text)
    except Exception as exc:
        raise ValueError(
            f"New Zealand timestamp has unsupported non-serializable timezone {tz!r}."
        ) from exc
    return text


def _encode_temporal_object_value(value: Any) -> Any:
    if _is_missing_scalar(value):
        return None
    if isinstance(value, pd.Timestamp):
        return {
            "kind": "pd_timestamp",
            "iso": value.isoformat(),
            "tz": _extract_reusable_tz_name(value.tz),
        }
    if isinstance(value, np.datetime64):
        return {
            "kind": "np_datetime64",
            "str": str(value),
            "dtype": str(value.dtype),
        }
    if isinstance(value, datetime.datetime):
        return {"kind": "py_datetime", "iso": value.isoformat()}
    if isinstance(value, datetime.date):
        return {"kind": "py_date", "iso": value.isoformat()}
    raise ValueError(
        f"Unsupported temporal object value {value!r} ({type(value).__name__})."
    )


def _decode_temporal_object_value(item: Any) -> Any:
    if item is None:
        return None
    if not isinstance(item, dict) or "kind" not in item:
        raise ValueError(f"Malformed serialized temporal object entry {item!r}.")
    kind = item["kind"]
    if kind == "pd_timestamp":
        ts = pd.Timestamp(item["iso"])
        if item.get("tz") is not None:
            ts = ts.tz_convert(item["tz"])
        return ts
    if kind == "np_datetime64":
        return np.datetime64(item["str"]).astype(item["dtype"])
    if kind == "py_datetime":
        return datetime.datetime.fromisoformat(item["iso"])
    if kind == "py_date":
        return datetime.date.fromisoformat(item["iso"])
    raise ValueError(f"Unsupported serialized temporal object kind {kind!r}.")


def _restore_nonfinite_float(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"__nonfinite__"}:
        token = value["__nonfinite__"]
        if token == "inf":
            return float("inf")
        if token == "-inf":
            return float("-inf")
        raise ValueError(f"Unsupported non-finite float marker {token!r}.")
    return value


def _datetime_unit_from_dtype(dtype: Any) -> str:
    unit = getattr(dtype, "unit", None)
    if isinstance(unit, str) and unit:
        return unit
    match = re.match(r"^datetime64\[([a-z]+)", str(dtype))
    return match.group(1) if match else "ns"


def _restore_datetime_series(
    values: list[Any], dtype_str: str, tz_str: Optional[str]
) -> pd.Series:
    unit = _datetime_unit_from_dtype(dtype_str)
    if tz_str is not None:
        parsed = pd.to_datetime(pd.Series(values), format="ISO8601", utc=True)
        return parsed.dt.as_unit(unit).dt.tz_convert(tz_str)
    parsed = pd.to_datetime(pd.Series(values), format="ISO8601")
    return parsed.dt.as_unit(unit)


def _serialize_index(index: pd.Index) -> dict[str, Any]:
    if isinstance(index, pd.MultiIndex):
        return {
            "kind": "multi",
            "levels": [_serialize_index(level) for level in index.levels],
            "codes": [code.tolist() for code in index.codes],
            "names": list(index.names),
        }
    if isinstance(index, pd.CategoricalIndex):
        categories = _validate_json_scalar_categories(
            index.categories.tolist(), str(index.name or "index")
        )
        return {
            "kind": "category",
            "categories": categories,
            "ordered": bool(index.ordered),
            "values": [
                _canonical_json_scalar(v, label="index") for v in index.tolist()
            ],
            "name": index.name,
        }
    if isinstance(index, pd.DatetimeIndex):
        return {
            "kind": "datetime",
            "values": [
                _canonical_json_scalar(v, label="index") for v in index.tolist()
            ],
            "name": index.name,
            "dtype": f"datetime64[{_datetime_unit_from_dtype(index.dtype)}]",
            "tz": _extract_reusable_tz_name(index.tz),
        }
    index_series = pd.Series(index)
    if _is_decimal_object_series(index_series):
        return {
            "kind": "decimal",
            "values": [
                None if _is_missing_scalar(v) else str(v) for v in index.tolist()
            ],
            "name": index.name,
        }
    if index.dtype == object:
        non_null = [v for v in index.tolist() if not _is_missing_scalar(v)]
        if any(not isinstance(v, (str, int, float, bool)) for v in non_null):
            raise ValueError(
                f"New Zealand index {index.name!r} contains unsupported object "
                f"label type {type(non_null[0]).__name__}."
            )
    return {
        "kind": "plain",
        "values": [_canonical_json_scalar(v, label="index") for v in index.tolist()],
        "name": index.name,
        "dtype": str(index.dtype),
    }


def _deserialize_index(spec: Optional[dict[str, Any]], length: int) -> pd.Index:
    if spec is None:
        return pd.RangeIndex(length)
    kind = spec.get("kind", "plain")
    if kind == "multi":
        levels = [
            _deserialize_index(level_spec, len(level_spec["values"]))
            for level_spec in spec["levels"]
        ]
        codes = spec["codes"]
        if codes and len(codes[0]) != length:
            raise ValueError(
                f"Serialized MultiIndex length {len(codes[0])} does not match "
                f"table length {length}."
            )
        return pd.MultiIndex(levels=levels, codes=codes, names=spec.get("names"))
    if kind == "category":
        values = spec["values"]
        if len(values) != length:
            raise ValueError(
                f"Serialized CategoricalIndex length {len(values)} does not match "
                f"table length {length}."
            )
        categories = _validate_json_scalar_categories(
            spec["categories"], str(spec.get("name") or "index")
        )
        cat = _build_validated_categorical(
            values,
            categories,
            ordered=bool(spec.get("ordered", False)),
            label=str(spec.get("name") or "index"),
        )
        return pd.CategoricalIndex(cat, name=spec.get("name"))
    if kind == "datetime":
        values = spec["values"]
        if len(values) != length:
            raise ValueError(
                f"Serialized DatetimeIndex length {len(values)} does not match "
                f"table length {length}."
            )
        restored_series = _restore_datetime_series(
            values,
            spec.get("dtype", "datetime64[ns]"),
            spec.get("tz"),
        )
        return pd.DatetimeIndex(restored_series, name=spec.get("name"))
    if kind == "decimal":
        values = spec["values"]
        if len(values) != length:
            raise ValueError(
                f"Serialized Decimal index length {len(values)} does not match "
                f"table length {length}."
            )
        return pd.Index(
            [None if v is None else Decimal(str(v)) for v in values],
            dtype=object,
            name=spec.get("name"),
        )
    if kind == "plain":
        values = [_restore_nonfinite_float(v) for v in spec["values"]]
        if len(values) != length:
            raise ValueError(
                f"Serialized index length {len(values)} does not match "
                f"table length {length}."
            )
        return pd.Index(values, dtype=spec.get("dtype"), name=spec.get("name"))
    raise ValueError(f"Unsupported serialized New Zealand index kind {kind!r}.")


class _NZSerializedTable(BaseModel):
    """Pydantic model for a JSON-serialized entity table so nested include/exclude
    filters operate natively through pydantic-core.
    """

    columns: list[str]
    dtypes: dict[str, Any]
    data: dict[str, list[Any]]
    index: dict[str, Any]


def _serialize_microdataframe(frame: MicroDataFrame) -> _NZSerializedTable:
    df = pd.DataFrame(frame)
    _validate_column_labels(df, "entity")
    dtypes: dict[str, Any] = {}
    columns_data: dict[str, list[Any]] = {}
    for col in df.columns:
        series = df[col]
        if isinstance(series.dtype, pd.CategoricalDtype):
            categories = _validate_json_scalar_categories(
                series.cat.categories.tolist(), col
            )
            dtypes[col] = {
                "kind": "category",
                "categories": categories,
                "ordered": bool(series.cat.ordered),
            }
            columns_data[col] = [
                _canonical_json_scalar(v, label=col) for v in series.tolist()
            ]
        elif isinstance(series.dtype, pd.BooleanDtype):
            dtypes[col] = "boolean"
            columns_data[col] = [
                None if _is_missing_scalar(v) else bool(v) for v in series.tolist()
            ]
        elif pd.api.types.is_datetime64_any_dtype(series.dtype):
            tz = getattr(series.dtype, "tz", None)
            dtypes[col] = {
                "kind": "datetime",
                "dtype": f"datetime64[{_datetime_unit_from_dtype(series.dtype)}]",
                "tz": _extract_reusable_tz_name(tz),
            }
            columns_data[col] = [
                _canonical_json_scalar(v, label=col) for v in series.tolist()
            ]
        elif _is_decimal_object_series(series):
            dtypes[col] = "decimal"
            columns_data[col] = [
                None if _is_missing_scalar(v) else str(v)
                for v in series.to_numpy(dtype=object)
            ]
        elif series.dtype == object and any(
            isinstance(
                v, (pd.Timestamp, np.datetime64, datetime.datetime, datetime.date)
            )
            for v in series.to_numpy(dtype=object)
            if not _is_missing_scalar(v)
        ):
            dtypes[col] = "temporal_object"
            columns_data[col] = [
                _encode_temporal_object_value(v) for v in series.to_numpy(dtype=object)
            ]
        else:
            _assert_scalar_object_series(series, col)
            dtypes[col] = str(series.dtype)
            columns_data[col] = [
                _canonical_json_scalar(v, label=col) for v in series.tolist()
            ]
    return _NZSerializedTable(
        columns=list(df.columns),
        dtypes=dtypes,
        data=columns_data,
        index=_serialize_index(df.index),
    )


def _is_numpy_bool_dtype_alias(dtype_spec: Any) -> bool:
    if not isinstance(dtype_spec, str):
        return False
    if dtype_spec in {"boolean", "decimal", "temporal_object"}:
        return False
    try:
        return np.dtype(dtype_spec).kind == "b"
    except TypeError:
        return False


def _deserialize_microdataframe(value: Any, weight_column: str) -> MicroDataFrame:
    if isinstance(value, MicroDataFrame):
        return value
    if isinstance(value, pd.DataFrame):
        if weight_column in value.columns:
            return MicroDataFrame(value, weights=weight_column)
        return MicroDataFrame(value)
    if isinstance(value, _NZSerializedTable):
        value = value.model_dump()
    if not isinstance(value, dict) or not {"columns", "dtypes", "data"} <= set(value):
        raise ValueError(
            "Serialized New Zealand entity table must contain 'columns', "
            "'dtypes', and 'data'."
        )
    columns = value["columns"]
    dtypes = value["dtypes"]
    raw_data = value["data"]
    expected_len: Optional[int] = None
    cols: dict[str, Any] = {}
    for col in columns:
        if not isinstance(col, str) or not col:
            raise ValueError(
                f"Serialized New Zealand column label must be a non-empty string, got {col!r}."
            )
        if col not in raw_data or col not in dtypes:
            raise ValueError(
                f"Serialized New Zealand table is missing data or dtype for column {col!r}."
            )
        dtype_spec = dtypes[col]
        col_values = raw_data[col]
        if not isinstance(col_values, list):
            raise ValueError(
                f"Serialized New Zealand column {col!r} values must be a list."
            )
        if expected_len is None:
            expected_len = len(col_values)
        elif len(col_values) != expected_len:
            raise ValueError(
                f"Serialized New Zealand column {col!r} has length {len(col_values)}, "
                f"expected {expected_len}."
            )
        if isinstance(dtype_spec, dict) and dtype_spec.get("kind") == "category":
            categories = _validate_json_scalar_categories(dtype_spec["categories"], col)
            cols[col] = _build_validated_categorical(
                col_values,
                categories,
                ordered=bool(dtype_spec.get("ordered", False)),
                label=col,
            )
        elif isinstance(dtype_spec, dict) and dtype_spec.get("kind") == "datetime":
            cols[col] = _restore_datetime_series(
                col_values,
                dtype_spec.get("dtype", "datetime64[ns]"),
                dtype_spec.get("tz"),
            )
        elif dtype_spec == "boolean":
            checked: list[Any] = []
            for item in col_values:
                if item is None:
                    checked.append(pd.NA)
                elif isinstance(item, bool):
                    checked.append(item)
                else:
                    raise ValueError(
                        f"Serialized nullable-boolean column {col!r} contains "
                        f"non-boolean value {item!r}."
                    )
            cols[col] = pd.array(checked, dtype="boolean")
        elif _is_numpy_bool_dtype_alias(dtype_spec):
            checked_bools: list[bool] = []
            for item in col_values:
                if isinstance(item, bool):
                    checked_bools.append(item)
                else:
                    raise ValueError(
                        f"Serialized boolean column {col!r} contains "
                        f"non-boolean value {item!r}."
                    )
            cols[col] = pd.Series(checked_bools, dtype=bool)
        elif dtype_spec == "decimal":
            cols[col] = pd.Series(
                [None if v is None else Decimal(str(v)) for v in col_values],
                dtype=object,
            )
        elif dtype_spec == "temporal_object":
            cols[col] = pd.Series(
                [_decode_temporal_object_value(v) for v in col_values],
                dtype=object,
            )
        else:
            restored_vals = [_restore_nonfinite_float(v) for v in col_values]
            series = pd.Series(restored_vals, dtype=dtype_spec)
            _assert_scalar_object_series(series, col)
            cols[col] = series
    index = _deserialize_index(value.get("index"), expected_len or 0)
    df = pd.DataFrame(cols)
    df.index = index
    if weight_column in df.columns:
        return MicroDataFrame(df, weights=weight_column)
    return MicroDataFrame(df)


class NZYearData(YearData):
    """Entity-level data for a single New Zealand tax year."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    person: MicroDataFrame
    family: MicroDataFrame
    household: MicroDataFrame

    @field_validator("person", mode="before")
    @classmethod
    def _validate_person(cls, value: Any) -> MicroDataFrame:
        return _deserialize_microdataframe(value, "person_weight")

    @field_validator("family", mode="before")
    @classmethod
    def _validate_family(cls, value: Any) -> MicroDataFrame:
        return _deserialize_microdataframe(value, "family_weight")

    @field_validator("household", mode="before")
    @classmethod
    def _validate_household(cls, value: Any) -> MicroDataFrame:
        return _deserialize_microdataframe(value, "household_weight")

    @model_serializer(mode="wrap")
    def _serialize_year_data(self, handler: Any, info: Any) -> dict[str, Any]:
        """Serialize entity tables through ``_NZSerializedTable`` while strictly
        honoring nested ``include`` and ``exclude`` filters (including ``__all__``
        and ``frozenset``).
        """
        out: dict[str, Any] = {}
        for entity_name in ("person", "family", "household"):
            included, sub_include, sub_exclude = _resolve_nested_serialization_filters(
                info.include, info.exclude, entity_name
            )
            if not included:
                continue
            serialized_table = _serialize_microdataframe(getattr(self, entity_name))
            out[entity_name] = serialized_table.model_dump(
                mode=info.mode,
                include=sub_include,
                exclude=sub_exclude,
                by_alias=info.by_alias,
                exclude_unset=info.exclude_unset,
                exclude_defaults=info.exclude_defaults,
                exclude_none=info.exclude_none,
            )
        return out

    @property
    def entity_data(self) -> dict[str, MicroDataFrame]:
        return {
            "person": self.person,
            "family": self.family,
            "household": self.household,
        }


class MicrocosmNewZealandDataset(Dataset):
    """New Zealand pilot dataset loaded from a Microcosm-NZ HDF5 artifact.

    ``year`` identifies the input dataset tax-year start year, matching
    Microcosm's NZ export contract (for example, ``2026`` for TY2026-27:
    1 April 2026 to 31 March 2027). ``policy_period`` is set on derived
    outputs and identifies the tax-year start year executed by Axiom.
    """

    dataset_kind: Literal["microcosm_nz"] = "microcosm_nz"
    data: Optional[NZYearData] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    policy_period: Optional[int] = None
    source_file_sha256: Optional[str] = None

    _unmanaged_hdf5_content: dict[str, list[str]] = PrivateAttr(default_factory=dict)

    _serialize_subclass_fields: ClassVar[bool] = True
    _TIME_PERIOD_KEY: ClassVar[str] = "_time_period"
    _METADATA_ATTRIBUTE: ClassVar[str] = "policyengine_metadata_json"
    _POLICY_PERIOD_ATTRIBUTE: ClassVar[str] = "policyengine_policy_period"
    _IS_OUTPUT_DATASET_ATTRIBUTE: ClassVar[str] = "policyengine_is_output_dataset"

    def load(self) -> None:
        if self.filepath is None:
            raise ValueError(
                "Cannot load a New Zealand pilot dataset without a filepath."
            )
        filepath = Path(self.filepath)
        # Read raw bytes once into a snapshot file so the digest and the tables
        # always come from the exact same immutable bytes (eliminating A->B->A races),
        # and defer mutating self until every validation succeeds.
        raw_bytes = filepath.read_bytes()
        snapshot_sha256 = sha256(raw_bytes).hexdigest()
        fd, snap_name = tempfile.mkstemp(prefix=".pe-nz-load-", suffix=".h5")
        snap_path = Path(snap_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
            with pd.HDFStore(snap_path, mode="r") as store:
                unmanaged = _inspect_unmanaged_hdf5_content(store)
                if f"/{self._TIME_PERIOD_KEY}" not in store.keys():
                    raise ValueError(
                        "New Zealand HDF5 dataset is missing required "
                        f"{self._TIME_PERIOD_KEY!r} key."
                    )
                stored_year = _parse_single_integer_period(
                    store[self._TIME_PERIOD_KEY], self._TIME_PERIOD_KEY
                )
                if stored_year != self.year:
                    raise ValueError(
                        "New Zealand dataset period mismatch: "
                        f"constructor year={self.year}, HDF5 "
                        f"{self._TIME_PERIOD_KEY}={stored_year}."
                    )
                person = _read_nz_hdf_table(store, "person")
                family = _read_nz_hdf_table(store, "family")
                household = _read_nz_hdf_table(store, "household")
                attributes = store.get_storer(self._TIME_PERIOD_KEY).attrs
                next_metadata = self.metadata
                metadata_json = getattr(attributes, self._METADATA_ATTRIBUTE, None)
                if metadata_json is not None:
                    stored_metadata = json.loads(str(metadata_json))
                    if self.metadata and self.metadata != stored_metadata:
                        raise ValueError(
                            "New Zealand dataset metadata differs from the "
                            "metadata stored in its HDF5 artifact."
                        )
                    next_metadata = stored_metadata
                next_policy_period = self.policy_period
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
                    next_policy_period = stored_policy_period
                next_is_output = self.is_output_dataset
                stored_is_output = getattr(
                    attributes, self._IS_OUTPUT_DATASET_ATTRIBUTE, None
                )
                if stored_is_output is not None:
                    next_is_output = bool(stored_is_output)
        finally:
            snap_path.unlink(missing_ok=True)

        person, family, household = _entities_with_household_weights(
            person, family, household
        )
        # Construct replacement NZYearData completely BEFORE mutating any field
        # on self so a construction error can never leave mixed state.
        next_data = NZYearData(
            person=MicroDataFrame(person, weights="person_weight"),
            family=MicroDataFrame(family, weights="family_weight"),
            household=MicroDataFrame(household, weights="household_weight"),
        )
        self.metadata = next_metadata
        self.policy_period = next_policy_period
        self.is_output_dataset = next_is_output
        self._unmanaged_hdf5_content = unmanaged
        self.source_file_sha256 = snapshot_sha256
        self.data = next_data

    def save(self) -> None:
        if self.data is None:
            raise ValueError("No data to save.")
        if self.filepath is None:
            raise ValueError(
                "Cannot save a New Zealand pilot dataset without a filepath."
            )
        if isinstance(self.year, bool) or not isinstance(self.year, int):
            raise ValueError(
                f"New Zealand dataset year must be an integer, got {self.year!r}."
            )
        if self._unmanaged_hdf5_content:
            raise ValueError(
                "Refusing to save New Zealand dataset loaded from an HDF5 artifact "
                f"containing unmanaged tables or attributes ({self._unmanaged_hdf5_content}) "
                "that save() would drop."
            )
        filepath = Path(self.filepath)
        if filepath.exists():
            with pd.HDFStore(filepath, mode="r") as existing:
                unmanaged = _inspect_unmanaged_hdf5_content(existing)
            if unmanaged:
                raise ValueError(
                    f"Refusing to overwrite HDF5 artifact {filepath} containing "
                    f"unmanaged tables or attributes ({unmanaged})."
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
        filepath.parent.mkdir(parents=True, exist_ok=True)
        # Write to a sibling temporary file, compute its digest BEFORE replacing
        # the destination, then atomically swap on success.
        fd, tmp_name = tempfile.mkstemp(
            dir=str(filepath.parent),
            prefix=f".{filepath.name}.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with pd.HDFStore(tmp_path, mode="w") as store:
                _put_nz_hdf_table(
                    store, "person", person.drop(columns=["person_weight"])
                )
                _put_nz_hdf_table(
                    store, "family", family.drop(columns=["family_weight"])
                )
                _put_nz_hdf_table(store, "household", household)
                store.put(
                    self._TIME_PERIOD_KEY,
                    pd.Series([int(self.year)], dtype="int64"),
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
                setattr(
                    attributes,
                    self._IS_OUTPUT_DATASET_ATTRIBUTE,
                    bool(self.is_output_dataset),
                )
            new_sha256 = _sha256_file(tmp_path)
            os.replace(tmp_path, filepath)
            self.source_file_sha256 = new_sha256
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
