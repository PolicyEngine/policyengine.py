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
strictly increasing, non-structural column names must belong to a single
entity, and total household weight must be strictly positive. Legacy files
carrying redundant ``person_weight`` or ``family_weight`` columns are accepted
only when every value matches the effective household weight exactly.
"""

import json
import os
import re
import tempfile
import warnings
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Literal, Optional

import numpy as np
import pandas as pd
from microdf import MicroDataFrame
from pydantic import ConfigDict, Field, PrivateAttr, field_serializer, field_validator

from policyengine.core import Dataset, YearData

_PYTABLES_FRAME_TABLE_CODEC_ATTR = "_microcosm_frame_table_codec"
_PYTABLES_FRAME_TABLE_CODEC_VERSION = 1
_PYTABLES_CATEGORICAL_CODEC_ATTR = "_policyengine_nz_categorical_codec"
_PYTABLES_DECIMAL_CODEC_ATTR = "_policyengine_nz_decimal_codec"
_KNOWN_HDF5_KEYS: frozenset[str] = frozenset(
    {"/person", "/family", "/household", "/_time_period"}
)
_PANDAS_INTERNAL_ATTRS: frozenset[str] = frozenset(
    {
        "data_columns",
        "encoding",
        "errors",
        "index_cols",
        "info",
        "levels",
        "nan_rep",
        "nblocks",
        "ndim",
        "non_index_axes",
        "pandas_type",
        "pandas_version",
        "table_type",
        "transposed",
        "values_cols",
    }
)
_PANDAS_VARIETY_ATTR_RE = re.compile(r"^(?:axis\d+|block\d+_items)_variety$")
_MANAGED_TABLE_ATTRS: frozenset[str] = frozenset(
    {
        _PYTABLES_FRAME_TABLE_CODEC_ATTR,
        _PYTABLES_CATEGORICAL_CODEC_ATTR,
        _PYTABLES_DECIMAL_CODEC_ATTR,
    }
)
_MANAGED_PERIOD_ATTRS: frozenset[str] = frozenset(
    {
        "policyengine_metadata_json",
        "policyengine_policy_period",
        "policyengine_is_output_dataset",
    }
)
_STRUCTURAL_COLUMNS: frozenset[str] = frozenset(
    {
        "person_id",
        "person_household_id",
        "person_family_id",
        "person_weight",
        "family_id",
        "family_household_id",
        "family_weight",
        "household_id",
        "household_weight",
    }
)


def _is_pandas_internal_attr(name: str) -> bool:
    return name in _PANDAS_INTERNAL_ATTRS or bool(_PANDAS_VARIETY_ATTR_RE.match(name))


def _unmanaged_attrs(attrs: Any, allowed: frozenset[str]) -> list[str]:
    names = list(getattr(attrs, "_v_attrnamesuser", ()))
    return sorted(
        name
        for name in names
        if name not in allowed and not _is_pandas_internal_attr(name)
    )


def _inspect_unmanaged_hdf5_content(store: pd.HDFStore) -> dict[str, list[str]]:
    """Return any extra HDF5 keys or unmanaged user attributes in ``store``."""
    unmanaged: dict[str, list[str]] = {}
    extra_keys = sorted(key for key in store.keys() if key not in _KNOWN_HDF5_KEYS)
    if extra_keys:
        unmanaged["extra_keys"] = extra_keys

    root = getattr(store, "root", None)
    if root is not None:
        root_attrs = _unmanaged_attrs(getattr(root, "_v_attrs", None), frozenset())
        if root_attrs:
            unmanaged["root_attrs"] = root_attrs

    for key in sorted(key for key in store.keys() if key in _KNOWN_HDF5_KEYS):
        storer = store.get_storer(key)
        if storer is None:
            continue
        allowed = (
            _MANAGED_PERIOD_ATTRS if key == "/_time_period" else _MANAGED_TABLE_ATTRS
        )
        extra_attrs = _unmanaged_attrs(storer.attrs, allowed)
        if extra_attrs:
            unmanaged[f"attrs:{key}"] = extra_attrs

    return unmanaged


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
    """Reject non-structural columns duplicated across entities (Microcosm Frame rule)."""
    owners: dict[str, str] = {}
    for entity_name, table in (
        ("person", person),
        ("family", family),
        ("household", household),
    ):
        for col in table.columns:
            name = str(col)
            if name in _STRUCTURAL_COLUMNS:
                continue
            if name in owners:
                raise ValueError(
                    f"New Zealand column {name!r} appears on multiple entities "
                    f"({owners[name]!r} and {entity_name!r}); Microcosm Frame "
                    "requires unique column ownership."
                )
            owners[name] = entity_name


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
    _validate_sorted_group_id("household", household, "household_id")
    _validate_sorted_group_id("family", family, "family_id")
    _validate_unique_column_ownership(person, family, household)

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
    non_null = [v for v in series.to_numpy(dtype=object) if not pd.isna(v)]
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
        if pd.isna(value):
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
    """Write an entity table in collision-free fixed HDF5 format.

    Fixed format avoids PyTables' ``nan_rep="nan"`` string corruption, avoids
    creating ``/<entity>/meta/<col>/meta`` sub-keys that break Microcosm's
    ``AxiomEntityTableDataset`` reader on categoricals, and preserves exact
    ``Decimal`` and Microcosm-compatible nullable-boolean columns.
    """
    columns_out: dict[Any, Any] = {}
    missing_bool_columns: list[str] = []
    categorical_specs: dict[str, dict[str, Any]] = {}
    decimal_columns: list[str] = []

    for column in table.columns:
        series = table[column]
        col_name = str(column)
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
                missing_bool_columns.append(col_name)
            else:
                columns_out[column] = pd.Series(
                    values,
                    index=series.index,
                    name=series.name,
                    dtype=np.bool_,
                    copy=False,
                )
        elif isinstance(series.dtype, pd.CategoricalDtype):
            categorical_specs[col_name] = {
                "categories": [
                    v.item() if isinstance(v, np.generic) else v
                    for v in series.cat.categories.tolist()
                ],
                "ordered": bool(series.cat.ordered),
            }
            columns_out[column] = series.astype(object)
        elif _is_decimal_object_series(series):
            decimal_columns.append(col_name)
            encoded = [
                None if pd.isna(v) else str(v) for v in series.to_numpy(dtype=object)
            ]
            columns_out[column] = pd.Series(
                encoded,
                index=series.index,
                name=series.name,
                dtype=object,
                copy=False,
            )
        else:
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
    if decimal_columns:
        setattr(
            attrs,
            _PYTABLES_DECIMAL_CODEC_ATTR,
            json.dumps(decimal_columns, separators=(",", ":")),
        )


def _read_nz_hdf_table(store: pd.HDFStore, key: str) -> pd.DataFrame:
    """Read an entity table from HDF5 and restore nullable-boolean, categorical,
    and exact-decimal codecs strictly.
    """
    table = store[key]
    attrs = store.get_storer(key).attrs
    raw_bool_codec = getattr(attrs, _PYTABLES_FRAME_TABLE_CODEC_ATTR, None)
    raw_cat_codec = getattr(attrs, _PYTABLES_CATEGORICAL_CODEC_ATTR, None)
    raw_dec_codec = getattr(attrs, _PYTABLES_DECIMAL_CODEC_ATTR, None)
    if raw_bool_codec is None and raw_cat_codec is None and raw_dec_codec is None:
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
        for column, spec in cat_specs.items():
            if column not in columns_out:
                raise ValueError(
                    f"New Zealand table {key!r} categorical codec names "
                    f"absent column {column!r}."
                )
            columns_out[column] = pd.Categorical(
                columns_out[column],
                categories=spec["categories"],
                ordered=bool(spec["ordered"]),
            )
    if raw_dec_codec is not None:
        dec_cols = json.loads(str(raw_dec_codec))
        for column in dec_cols:
            if column not in columns_out:
                raise ValueError(
                    f"New Zealand table {key!r} decimal codec names "
                    f"absent column {column!r}."
                )
            series = columns_out[column]
            decoded = [
                None if pd.isna(v) else Decimal(str(v))
                for v in series.to_numpy(dtype=object)
            ]
            columns_out[column] = pd.Series(
                decoded,
                index=series.index,
                name=series.name,
                dtype=object,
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
    if pd.isna(raw) or isinstance(raw, (bool, np.bool_)):
        raise ValueError(f"New Zealand HDF5 {key!r} must be an integer, got {raw!r}.")
    return int(raw)


def _serialize_index(index: pd.Index) -> dict[str, Any]:
    return {
        "values": [
            None if pd.isna(v) else (v.item() if isinstance(v, np.generic) else v)
            for v in index.tolist()
        ],
        "name": index.name,
        "dtype": str(index.dtype),
    }


def _deserialize_index(spec: Optional[dict[str, Any]], length: int) -> pd.Index:
    if spec is None:
        return pd.RangeIndex(length)
    values = spec["values"]
    if len(values) != length:
        raise ValueError(
            f"Serialized index length {len(values)} does not match table length {length}."
        )
    dtype = spec.get("dtype")
    name = spec.get("name")
    return pd.Index(values, dtype=dtype, name=name)


def _serialize_microdataframe(frame: MicroDataFrame) -> dict[str, Any]:
    df = pd.DataFrame(frame)
    dtypes: dict[str, Any] = {}
    columns_data: dict[str, list[Any]] = {}
    for col in df.columns:
        series = df[col]
        col_name = str(col)
        if isinstance(series.dtype, pd.CategoricalDtype):
            dtypes[col_name] = {
                "kind": "category",
                "categories": [
                    v.item() if isinstance(v, np.generic) else v
                    for v in series.cat.categories.tolist()
                ],
                "ordered": bool(series.cat.ordered),
            }
            columns_data[col_name] = [
                None if pd.isna(v) else (v.item() if isinstance(v, np.generic) else v)
                for v in series.tolist()
            ]
        elif isinstance(series.dtype, pd.BooleanDtype):
            dtypes[col_name] = "boolean"
            columns_data[col_name] = [
                None if pd.isna(v) else bool(v) for v in series.tolist()
            ]
        elif _is_decimal_object_series(series):
            dtypes[col_name] = "decimal"
            columns_data[col_name] = [
                None if pd.isna(v) else str(v) for v in series.to_numpy(dtype=object)
            ]
        else:
            dtypes[col_name] = str(series.dtype)
            columns_data[col_name] = [
                None if pd.isna(v) else (v.item() if isinstance(v, np.generic) else v)
                for v in series.tolist()
            ]
    return {
        "columns": [str(c) for c in df.columns],
        "dtypes": dtypes,
        "data": columns_data,
        "index": _serialize_index(df.index),
    }


def _deserialize_microdataframe(value: Any, weight_column: str) -> MicroDataFrame:
    if isinstance(value, MicroDataFrame):
        return value
    if isinstance(value, pd.DataFrame):
        if weight_column in value.columns:
            return MicroDataFrame(value, weights=weight_column)
        return MicroDataFrame(value)
    if not isinstance(value, dict) or not {"columns", "dtypes", "data"} <= set(value):
        raise ValueError(
            "Serialized New Zealand entity table must contain 'columns', "
            "'dtypes', and 'data'."
        )
    cols: dict[str, Any] = {}
    dtypes = value["dtypes"]
    raw_data = value["data"]
    expected_len: Optional[int] = None
    for col in value["columns"]:
        dtype_spec = dtypes[col]
        col_values = raw_data[col]
        if expected_len is None:
            expected_len = len(col_values)
        if isinstance(dtype_spec, dict) and dtype_spec.get("kind") == "category":
            cols[col] = pd.Categorical(
                col_values,
                categories=dtype_spec["categories"],
                ordered=bool(dtype_spec.get("ordered", False)),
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
        elif dtype_spec == "decimal":
            cols[col] = pd.Series(
                [None if v is None else Decimal(str(v)) for v in col_values],
                dtype=object,
            )
        else:
            cols[col] = pd.Series(col_values, dtype=dtype_spec)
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

    @field_serializer("person", "family", "household")
    def _serialize_entity_table(self, value: MicroDataFrame) -> dict[str, Any]:
        return _serialize_microdataframe(value)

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

    _unmanaged_hdf5_content: dict[str, list[str]] = PrivateAttr(default_factory=dict)

    _TIME_PERIOD_KEY: ClassVar[str] = "_time_period"
    _METADATA_ATTRIBUTE: ClassVar[str] = "policyengine_metadata_json"
    _POLICY_PERIOD_ATTRIBUTE: ClassVar[str] = "policyengine_policy_period"
    _IS_OUTPUT_DATASET_ATTRIBUTE: ClassVar[str] = "policyengine_is_output_dataset"

    def load(self) -> None:
        if self.filepath is None:
            raise ValueError(
                "Cannot load a New Zealand pilot dataset without a filepath."
            )
        with pd.HDFStore(self.filepath, mode="r") as store:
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
            stored_is_output = getattr(
                attributes, self._IS_OUTPUT_DATASET_ATTRIBUTE, None
            )
            if stored_is_output is not None:
                self.is_output_dataset = bool(stored_is_output)

        person, family, household = _entities_with_household_weights(
            person, family, household
        )
        self._unmanaged_hdf5_content = unmanaged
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
        # Write to a sibling temporary file and atomically replace on success
        # so a serialization error can never truncate an existing destination.
        fd, tmp_name = tempfile.mkstemp(
            dir=str(filepath.parent),
            prefix=f".{filepath.name}.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with pd.HDFStore(tmp_path, mode="w") as store:
                # Microcosm stores explicit calibrated weights on households only;
                # family and person weights are derived from households on load.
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
            os.replace(tmp_path, filepath)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
