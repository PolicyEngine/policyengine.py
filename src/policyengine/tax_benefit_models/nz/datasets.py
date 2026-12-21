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
        "data_columns",
        "encoding",
        "errors",
        "index_cols",
        "info",
        "levels",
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
        "encoding",
        "errors",
        "index_variety",
        "name",
        "nblocks",
        "ndim",
        "pandas_type",
        "pandas_version",
        "transposed",
    }
)
_PANDAS_LEAF_ATTRS: frozenset[str] = frozenset(
    {
        "dtype",
        "index_kind",
        "kind",
        "name",
        "transposed",
        "value_type",
        "values_dtype",
        "values_kind",
        "values_meta",
    }
)
_PANDAS_VARIETY_ATTR_RE = re.compile(r"^(?:axis\d+|block\d+_items)_variety$")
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


def _sha256_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _is_pandas_group_attr(name: str, pandas_type: Optional[str]) -> bool:
    if _PANDAS_VARIETY_ATTR_RE.match(name):
        return True
    if pandas_type in {"frame_table", "series_table"}:
        return name in _PANDAS_GROUP_ATTRS_TABLE
    if pandas_type in {"frame", "series"}:
        return name in _PANDAS_GROUP_ATTRS_FIXED
    return name in _PANDAS_GROUP_ATTRS_TABLE or name in _PANDAS_GROUP_ATTRS_FIXED


def _inspect_unmanaged_hdf5_content(store: pd.HDFStore) -> dict[str, list[str]]:
    """Inspect the full underlying PyTables HDF5 tree for unmanaged nodes or attrs."""
    unmanaged: dict[str, list[str]] = {}
    handle = getattr(store, "_handle", None)
    if handle is None:
        return unmanaged

    extra_nodes: list[str] = []
    for node in handle.walk_nodes("/"):
        pathname: str = node._v_pathname
        attrs = node._v_attrs
        user_attrs = sorted(getattr(attrs, "_v_attrnamesuser", ()))
        if pathname == "/":
            if user_attrs:
                unmanaged["root_attrs"] = user_attrs
            continue

        parts = [p for p in pathname.split("/") if p]
        top = parts[0]
        if top not in _KNOWN_TOP_GROUPS:
            if len(parts) == 1:
                extra_nodes.append(pathname)
            continue

        if len(parts) == 1:
            pandas_type = getattr(attrs, "pandas_type", None)
            if isinstance(pandas_type, bytes):
                pandas_type = pandas_type.decode("utf-8", errors="ignore")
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
        else:
            extra = [a for a in user_attrs if a not in _PANDAS_LEAF_ATTRS]
            if extra:
                unmanaged[f"attrs:{pathname}"] = extra

    if extra_nodes:
        unmanaged["extra_nodes"] = sorted(extra_nodes)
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
    """Reject columns duplicated across entities or structural columns on the wrong entity."""
    owners: dict[str, str] = {}
    for entity_name, table in (
        ("person", person),
        ("family", family),
        ("household", household),
    ):
        for col in table.columns:
            name = str(col)
            expected_owner = _STRUCTURAL_OWNER.get(name)
            if expected_owner is not None and expected_owner != entity_name:
                raise ValueError(
                    f"New Zealand structural column {name!r} belongs on entity "
                    f"{expected_owner!r}, not {entity_name!r}."
                )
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


def _validate_json_scalar_categories(categories: list[Any], label: str) -> list[Any]:
    normalized: list[Any] = []
    for raw in categories:
        val = raw.item() if isinstance(raw, np.generic) else raw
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


def _validate_categorical_values_against_categories(
    values: Any, categories: list[Any], label: str
) -> None:
    allowed = set(categories)
    for raw in values:
        if pd.isna(raw):
            continue
        val = raw.item() if isinstance(raw, np.generic) else raw
        if val not in allowed:
            raise ValueError(
                f"New Zealand categorical {label!r} contains value {val!r} "
                f"absent from declared categories {categories!r}."
            )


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
    ``Decimal`` objects directly for both PolicyEngine and Microcosm readers.
    """
    columns_out: dict[Any, Any] = {}
    missing_bool_columns: list[str] = []
    categorical_specs: dict[str, dict[str, Any]] = {}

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
            categories = _validate_json_scalar_categories(
                series.cat.categories.tolist(), col_name
            )
            categorical_specs[col_name] = {
                "categories": categories,
                "ordered": bool(series.cat.ordered),
            }
            columns_out[column] = series.astype(object)
        else:
            # Validate mixed Decimal columns fail-fast; pure Decimal object
            # columns are stored natively in fixed format for Microcosm interop.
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
            _validate_categorical_values_against_categories(
                columns_out[column].to_numpy(dtype=object),
                categories,
                f"{key}.{column}",
            )
            columns_out[column] = pd.Categorical(
                columns_out[column],
                categories=categories,
                ordered=bool(spec["ordered"]),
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


def _canonical_json_scalar(value: Any) -> Any:
    if pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, pd.Timedelta):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, np.generic):
        return value.item()
    return value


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
            "values": [_canonical_json_scalar(v) for v in index.tolist()],
            "name": index.name,
        }
    if isinstance(index, pd.DatetimeIndex):
        return {
            "kind": "datetime",
            "values": [_canonical_json_scalar(v) for v in index.tolist()],
            "name": index.name,
            "dtype": str(index.dtype),
        }
    return {
        "kind": "plain",
        "values": [_canonical_json_scalar(v) for v in index.tolist()],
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
        _validate_categorical_values_against_categories(
            values, categories, str(spec.get("name") or "index")
        )
        return pd.CategoricalIndex(
            values,
            categories=categories,
            ordered=bool(spec.get("ordered", False)),
            name=spec.get("name"),
        )
    if kind == "datetime":
        values = spec["values"]
        if len(values) != length:
            raise ValueError(
                f"Serialized DatetimeIndex length {len(values)} does not match "
                f"table length {length}."
            )
        return pd.DatetimeIndex(pd.to_datetime(values), name=spec.get("name"))
    if kind == "plain":
        values = spec["values"]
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
    dtypes: dict[str, Any] = {}
    columns_data: dict[str, list[Any]] = {}
    for col in df.columns:
        series = df[col]
        col_name = str(col)
        if isinstance(series.dtype, pd.CategoricalDtype):
            categories = _validate_json_scalar_categories(
                series.cat.categories.tolist(), col_name
            )
            dtypes[col_name] = {
                "kind": "category",
                "categories": categories,
                "ordered": bool(series.cat.ordered),
            }
            columns_data[col_name] = [
                _canonical_json_scalar(v) for v in series.tolist()
            ]
        elif isinstance(series.dtype, pd.BooleanDtype):
            dtypes[col_name] = "boolean"
            columns_data[col_name] = [
                None if pd.isna(v) else bool(v) for v in series.tolist()
            ]
        elif pd.api.types.is_datetime64_any_dtype(series.dtype):
            dtypes[col_name] = {"kind": "datetime", "dtype": str(series.dtype)}
            columns_data[col_name] = [
                _canonical_json_scalar(v) for v in series.tolist()
            ]
        elif _is_decimal_object_series(series):
            dtypes[col_name] = "decimal"
            columns_data[col_name] = [
                None if pd.isna(v) else str(v) for v in series.to_numpy(dtype=object)
            ]
        elif series.dtype == object and any(
            isinstance(v, (pd.Timestamp, datetime.datetime, datetime.date))
            for v in series.to_numpy(dtype=object)
            if not pd.isna(v)
        ):
            dtypes[col_name] = "date_object"
            columns_data[col_name] = [
                _canonical_json_scalar(v) for v in series.to_numpy(dtype=object)
            ]
        else:
            dtypes[col_name] = str(series.dtype)
            columns_data[col_name] = [
                _canonical_json_scalar(v) for v in series.tolist()
            ]
    return _NZSerializedTable(
        columns=[str(c) for c in df.columns],
        dtypes=dtypes,
        data=columns_data,
        index=_serialize_index(df.index),
    )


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
            categories = _validate_json_scalar_categories(dtype_spec["categories"], col)
            _validate_categorical_values_against_categories(col_values, categories, col)
            cols[col] = pd.Categorical(
                col_values,
                categories=categories,
                ordered=bool(dtype_spec.get("ordered", False)),
            )
        elif isinstance(dtype_spec, dict) and dtype_spec.get("kind") == "datetime":
            cols[col] = pd.to_datetime(pd.Series(col_values))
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
        elif dtype_spec in ("bool", "bool_"):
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
        elif dtype_spec == "date_object":
            cols[col] = pd.Series(
                [
                    None if v is None else datetime.date.fromisoformat(str(v))
                    for v in col_values
                ],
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

    @model_serializer(mode="wrap")
    def _serialize_year_data(self, handler: Any, info: Any) -> dict[str, Any]:
        """Serialize entity tables through ``_NZSerializedTable`` so nested
        ``include`` and ``exclude`` filters apply to table fields natively.
        """
        include_spec = info.include
        exclude_spec = info.exclude
        out: dict[str, Any] = {}
        for entity_name in ("person", "family", "household"):
            if include_spec is not None:
                if isinstance(include_spec, set) and entity_name not in include_spec:
                    continue
                if isinstance(include_spec, dict) and entity_name not in include_spec:
                    continue
            if exclude_spec is not None:
                if isinstance(exclude_spec, set) and entity_name in exclude_spec:
                    continue
                if (
                    isinstance(exclude_spec, dict)
                    and exclude_spec.get(entity_name) is True
                ):
                    continue
            sub_include: Any = None
            if isinstance(include_spec, dict) and entity_name in include_spec:
                nested = include_spec[entity_name]
                if nested is not True:
                    sub_include = nested
            sub_exclude: Any = None
            if isinstance(exclude_spec, dict) and entity_name in exclude_spec:
                nested = exclude_spec[entity_name]
                if nested is not True:
                    sub_exclude = nested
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
        file_sha256 = _sha256_file(filepath)
        with pd.HDFStore(filepath, mode="r") as store:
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
        self.source_file_sha256 = file_sha256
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
            self.source_file_sha256 = _sha256_file(filepath)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
