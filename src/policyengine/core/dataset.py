from typing import Optional
from uuid import uuid4

import numpy as np
import pandas as pd
from microdf import MicroDataFrame, MicroSeries
from pydantic import BaseModel, ConfigDict, Field

from .tax_benefit_model import TaxBenefitModel


class YearData(BaseModel):
    """Base class for entity-level data for a single year."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def entity_data(self) -> dict[str, MicroDataFrame]:
        """Return a dictionary of entity names to their data.

        This should be implemented by subclasses to return the appropriate entities.
        """
        raise NotImplementedError("Subclasses must implement entity_data property")

    @property
    def person_entity(self) -> str:
        """Return the name of the person-level entity.

        Defaults to 'person' but can be overridden by subclasses.
        """
        return "person"

    def map_to_entity(
        self,
        source_entity: str,
        target_entity: str,
        columns: Optional[list[str]] = None,
        values: list | np.ndarray | None = None,
        how: str = "sum",
    ) -> MicroDataFrame | MicroSeries:
        """Map data from source entity to target entity using join keys.

        Args:
            source_entity (str): The source entity name.
            target_entity (str): The target entity name.
            columns (list[str], optional): List of column names to map. If None, maps all columns.
            values: List or array of values in source row order. Overrides columns.
            how (str): Aggregation method ('sum' or 'first') when mapping to higher-level entities (default 'sum').

        Returns:
            A MicroSeries with target weights when you supply values.
            Otherwise, a MicroDataFrame with target weights.

        Raises:
            ValueError: If source or target entity is invalid.
        """
        return map_to_entity(
            entity_data=self.entity_data,
            source_entity=source_entity,
            target_entity=target_entity,
            person_entity=self.person_entity,
            columns=columns,
            values=values,
            how=how,
        )


class Dataset(BaseModel):
    """Base class for datasets.

    The data field contains entity-level data as a BaseModel with DataFrame fields.

    Example:
        class YearData(BaseModel):
            model_config = ConfigDict(arbitrary_types_allowed=True)
            person: pd.DataFrame
            household: pd.DataFrame

        class MyDataset(Dataset):
            data: Optional[YearData] = None
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str
    description: str
    # Optional so in-memory / derived datasets (e.g. a region-scoped copy)
    # can exist without a disk destination. save() raises if it is None.
    filepath: Optional[str] = None
    is_output_dataset: bool = False
    tax_benefit_model: Optional[TaxBenefitModel] = None
    year: int

    data: Optional[BaseModel] = None


def map_to_entity(
    entity_data: dict[str, MicroDataFrame],
    source_entity: str,
    target_entity: str,
    person_entity: str = "person",
    columns: Optional[list[str]] = None,
    values: list | np.ndarray | None = None,
    how: str = "sum",
) -> MicroDataFrame | MicroSeries:
    """Map data from source entity to target entity using join keys.

    This is a generic entity mapping utility that handles:
    - Same entity mapping (preserves row order and weights)
    - Person to group entity mapping (aggregates values)
    - Group to person entity mapping (expands values)
    - Group to group entity mapping (aggregates through person entity)

    Args:
        entity_data: Dictionary mapping entity names to their MicroDataFrame data
        source_entity: The source entity name
        target_entity: The target entity name
        person_entity: The name of the person entity (default "person")
        columns: List of column names to map. If None, maps all columns
        values: List or array of values in source row order. Overrides columns.
        how: Aggregation method (default 'sum')
            - For person → group: 'sum' (aggregate), 'first' (take first value)
            - For group → person: 'project' (broadcast), 'divide' (split equally)
            - For group → group: 'sum', 'first', 'project', 'divide'
              'divide' divides each source value by its member count and
              sums the resulting shares by target group. Members with no
              target link count but pass their share to no target. Totals
              can round or overflow.

    Returns:
        A MicroSeries with target weights when you supply values.
        Otherwise, a MicroDataFrame with target weights.

    Raises:
        ValueError: If source or target entity is invalid or unsupported aggregation method
    """
    valid_entities = set(entity_data.keys())

    if source_entity not in valid_entities:
        raise ValueError(
            f"Invalid source entity '{source_entity}'. Must be one of {valid_entities}"
        )
    if target_entity not in valid_entities:
        raise ValueError(
            f"Invalid target entity '{target_entity}'. Must be one of {valid_entities}"
        )

    # Get source data (convert to plain DataFrame to avoid weighted operations during mapping)
    source_df = pd.DataFrame(entity_data[source_entity])

    target_weight = f"{target_entity}_weight"
    return_series = values is not None
    if values is not None and len(values) != len(source_df):
        raise ValueError(
            f"Length of values ({len(values)}) must match source entity length ({len(source_df)})"
        )

    if values is not None or columns:
        # Cross-entity joins supply the target weights. Same-entity maps
        # need to keep them alongside the IDs when selecting columns.
        required = {col for col in source_df.columns if str(col).endswith("_id")}
        if source_entity == target_entity:
            required.add(target_weight)

        if values is not None:
            source_df = source_df[list(required)].copy()
            source_df["__mapped_value"] = values
        elif columns:
            source_df = source_df[list(set(columns) | required)]

    if source_entity == target_entity:
        result = MicroDataFrame(source_df, weights=target_weight)
        if return_series:
            return result["__mapped_value"]
        return result

    # Get target data and key
    target_df = pd.DataFrame(entity_data[target_entity])
    target_key = f"{target_entity}_id"
    value_cols = [
        col for col in source_df.columns if not str(col).endswith(("_id", "_weight"))
    ]
    if len(set(value_cols)) < len(value_cols) and (
        target_entity != person_entity or how == "divide"
    ):
        raise ValueError(f"Can't combine columns that share a label: {value_cols}")

    # Person to group entity: aggregate person-level data to group level
    if source_entity == person_entity and target_entity != person_entity:
        # Check for both naming patterns: "entity_id" and "person_entity_id"
        person_target_key = f"{person_entity}_{target_entity}_id"
        join_key = (
            person_target_key if person_target_key in source_df.columns else target_key
        )

        if join_key in source_df.columns:
            links, ids = source_df[join_key], target_df[target_key]
            if links.dtype == ids.dtype == np.dtype("int64"):
                # Grouping already numbers these exact keys in sorted order.
                # Negative IDs here are real IDs, including -1.
                keys, targets = links.to_numpy(), ids.to_numpy()
            else:
                members, targets = _number_ids(links, ids)
                keys = _group_keys(members)
            grouped = source_df[value_cols].groupby(keys, sort=True)
            if how == "sum":
                aggregated = grouped.sum()
            elif how == "first":
                aggregated = grouped.first()
            else:
                raise ValueError(f"Unsupported aggregation method: {how}")

            result = _add_to_target(
                target_df[[target_key, target_weight]], aggregated, targets
            )
            result_df = MicroDataFrame(result, weights=target_weight)
            if return_series:
                return result_df["__mapped_value"]
            return result_df

    # Group entity to person: expand group-level data to person level
    if source_entity != person_entity and target_entity == person_entity:
        # Default to 'project' (broadcast) for group -> person if 'sum' was provided
        if how == "sum":
            how = "project"
        if how not in ["project", "divide"]:
            raise ValueError(
                f"Unsupported aggregation method for group->person: {how}. Use 'project' or 'divide'."
            )

        source_key = f"{source_entity}_id"
        # Check for both naming patterns
        person_source_key = f"{person_entity}_{source_entity}_id"
        join_key = (
            person_source_key if person_source_key in target_df.columns else source_key
        )

        if join_key in target_df.columns:
            members, sources = _number_ids(
                target_df[join_key], _source_ids(source_df, source_key, join_key)
            )
            source_df = _keep_groups_with_members(
                source_df.drop(columns=[source_key, join_key], errors="ignore"),
                sources,
                members,
                divide=value_cols if how == "divide" else [],
            )
            if (_count_members(members, sources) == 0).any():
                # A person with no group has no value for the group's other IDs.
                # Nullable integers leave the IDs of everyone else unrounded.
                source_df = source_df.astype(
                    {
                        col: pd.Series(dtype=dtype).convert_dtypes().dtype
                        for col, dtype in source_df.dtypes.items()
                        if str(col).endswith("_id") and dtype.kind in "iu"
                    }
                )
            result = (
                target_df.set_axis(members)
                .merge(source_df, how="left", left_index=True, right_index=True)
                .reset_index(drop=True)
            )

            result_df = MicroDataFrame(result, weights=target_weight)
            if return_series:
                return result_df["__mapped_value"]
            return result_df

    # Group to group: go through person table
    if source_entity != person_entity and target_entity != person_entity:
        # Get person link table with both entity IDs
        person_df = pd.DataFrame(entity_data[person_entity])
        source_key = f"{source_entity}_id"

        # Check for both naming patterns for person-level links
        person_source_key = f"{person_entity}_{source_entity}_id"
        person_target_key = f"{person_entity}_{target_entity}_id"

        # Determine which keys exist in person table
        source_link_key = (
            person_source_key if person_source_key in person_df.columns else source_key
        )
        target_link_key = (
            person_target_key if person_target_key in person_df.columns else target_key
        )

        # Link source -> person -> target
        if (
            source_link_key in person_df.columns
            and target_link_key in person_df.columns
        ):
            source_links, sources = _number_ids(
                person_df[source_link_key],
                _source_ids(source_df, source_key, source_link_key),
            )
            target_links, targets = _number_ids(
                person_df[target_link_key], target_df[target_key]
            )
            links = pd.DataFrame({"source": source_links, "target": target_links})
            links = links[source_links >= 0]
            if how != "divide":
                # Divide needs one link per member so each share reaches its target.
                links = links.drop_duplicates()
            values = _keep_groups_with_members(
                source_df[value_cols],
                sources,
                source_links,
                divide=value_cols if how == "divide" else [],
            )
            rows = pd.DataFrame({"source": values.index, "row": np.arange(len(values))})
            links = rows.merge(links, on="source")
            grouped = values.iloc[links["row"]].groupby(
                _group_keys(links["target"].to_numpy())
            )
            if how in ["sum", "divide"]:
                aggregated = grouped.sum()
            elif how in ["first", "project"]:
                # Project takes the first value too (broadcast to target groups)
                aggregated = grouped.first()
            else:
                raise ValueError(f"Unsupported aggregation method: {how}")

            result = _add_to_target(
                target_df[[target_key, target_weight]], aggregated, targets
            )
            result_df = MicroDataFrame(result, weights=target_weight)
            if return_series:
                return result_df["__mapped_value"]
            return result_df

    raise ValueError(f"Unsupported mapping from {source_entity} to {target_entity}")


def _source_ids(source: pd.DataFrame, key: str, link_key: str) -> pd.Series:
    """The source's own IDs, from its ID column or else from a column or index
    level named like the people's link to it."""
    for column in (key, link_key):
        if column in source.columns:
            return source[column]
    index = source.index
    level = index.get_level_values(link_key)
    if isinstance(index, pd.MultiIndex):
        # With an ID missing, the line above has made floats of whole numbers.
        number = index.names.index(link_key)
        ids = pd.Series(index.levels[number], dtype=object)
        return ids.reindex(index.codes[number])
    return pd.Series(level, dtype=level.dtype)


def _plain(value: object) -> object:
    """A numpy value as the Python or pandas value that equals it."""
    if isinstance(value, np.datetime64):
        return pd.Timestamp(value)
    return value.item() if isinstance(value, np.generic) else value


def _kind(ids: pd.Series) -> str | None:
    """What the IDs are, or None if there are none or they're a mixture."""
    kind = pd.api.types.infer_dtype(ids)
    if kind in ("integer", "floating", "mixed-integer-float", "decimal", "boolean"):
        return "number"
    return None if kind in ("empty", "mixed", "mixed-integer") else kind


def _integer_ids(columns: tuple[pd.Series, ...]) -> list[pd.Series] | None:
    """Use a common nullable integer dtype only when every ID fits exactly."""
    for column in columns:
        dtype = column.dtype
        if not isinstance(dtype, np.dtype) or dtype.kind not in "iuf":
            return None
        values = column.to_numpy()
        if dtype.kind == "f":
            # Ignore NaNs but reject infinities and floats outside the range
            # where consecutive integers have distinct binary64 values.
            if np.fmax.reduce(np.abs(values), initial=0) > np.float64(2**53):
                return None
            if not ((values == np.trunc(values)) | np.isnan(values)).all():
                return None
        elif dtype.kind == "u" and int(values.max(initial=0)) >= 2**63:
            return None
    return [column.astype("Int64") for column in columns]


def _number_ids(*columns: pd.Series) -> list[np.ndarray]:
    """Give equal IDs the same number in every column, and missing IDs -1.

    pandas can convert IDs to floats when it joins, groups or counts them,
    which rounds some integers above 2**53 to their neighbours. Joins on these
    small numbers can't.
    """
    dtypes = {str(column.dtype) for column in columns}
    if dtypes in ({"int64"}, {"int32"}, {"float64"}):
        ids = pd.concat(columns, ignore_index=True)
    elif (integers := _integer_ids(columns)) is not None:
        ids = pd.concat(integers, ignore_index=True)
    else:
        # Python compares whole numbers and floats at their exact values.
        boxed = [
            pd.Series(
                [_plain(value) for value in column.astype(object)],
                dtype=object,
                name=column.name,
            )
            for column in columns
        ]
        kinds = [_kind(ids) for ids in boxed]
        if len(set(kinds) - {None}) > 1:
            names = [f"'{ids.name}' ({kind})" for ids, kind in zip(boxed, kinds)]
            raise ValueError(
                f"IDs of different kinds can't match: {' and '.join(names)}."
            )
        ids = pd.concat(boxed, ignore_index=True)
    try:
        # Number groups in the order of their IDs, as grouping by the IDs
        # did, so sums add up in the same order.
        numbers, _ = pd.factorize(ids, sort=True)
    except TypeError:
        numbers, _ = pd.factorize(ids)
    return np.split(numbers, np.cumsum([len(column) for column in columns])[:-1])


def _group_keys(codes: np.ndarray) -> np.ndarray | pd.arrays.IntegerArray:
    """Let pandas skip missing links in place. Dropping those rows first can
    make the keys sorted and change how pandas sums floating-point values.
    """
    missing = codes < 0
    if missing.any():
        return pd.arrays.IntegerArray(codes, missing)
    return codes


def _count_members(groups: np.ndarray, members: np.ndarray) -> np.ndarray:
    """How many of ``members`` are in each of ``groups``. A missing ID is not
    a group, so it has none."""
    counts = np.bincount(members[members >= 0], minlength=groups.max(initial=0) + 1)
    return np.where(groups >= 0, counts[groups], 0)


def _keep_groups_with_members(
    df: pd.DataFrame, groups: np.ndarray, members: np.ndarray, divide: list[str]
) -> pd.DataFrame:
    """Drop the groups with no members and number the rest in the index.

    Divides the ``divide`` columns by the number of members.
    """
    sizes = _count_members(groups, members)
    kept = sizes > 0
    df = df[kept].set_axis(groups[kept])
    for col in divide:
        df[col] = df[col] / sizes[kept]
    return df


def _add_to_target(
    target: pd.DataFrame, aggregated: pd.DataFrame, targets: np.ndarray
) -> pd.DataFrame:
    """Put each target's aggregate beside its ID and weight, 0 if it has none.
    Sorts by the target's index, then numbers the rows."""
    matched = aggregated.reindex(targets).fillna(0)
    result = pd.concat([target, matched.set_axis(target.index)], axis=1)
    return result.sort_index(kind="stable").reset_index(drop=True)
