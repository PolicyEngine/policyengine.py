from datetime import timedelta
from decimal import MAX_EMAX, Decimal, localcontext
from fractions import Fraction
from math import copysign, ldexp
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
        columns: list[str] = None,
        values: list = None,
        how: str = "sum",
    ) -> MicroDataFrame | MicroSeries:
        """Map data from source entity to target entity using join keys.

        Args:
            source_entity (str): The source entity name.
            target_entity (str): The target entity name.
            columns (list[str], optional): List of column names to map. If None, maps all columns.
            values (list, optional): Values to map in source-row order.
            how (str): Aggregation method (default 'sum'). See the module-level
                map_to_entity for the methods each direction accepts.

        Returns:
            A weighted MicroSeries when passing values, or a MicroDataFrame
            when mapping columns.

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


def _split_decimal_share(value: Decimal, pair_count: int, source_count: int) -> Decimal:
    if not value.is_finite():
        return value / source_count

    # Multiply only the coefficient so the intermediate cannot become subnormal.
    parts = value.as_tuple()
    precision = len(parts.digits) + len(str(pair_count))
    with localcontext(prec=precision, Emax=MAX_EMAX, clamp=0):
        product = Decimal((0, parts.digits, 0)) * pair_count

    digits = product.as_tuple().digits
    exponent = int(parts.exponent)
    # Scale both operands down equally if the numerator's adjusted exponent
    # would be too large to represent. Only the final division uses the
    # caller's precision, exponent limits and traps.
    shift = max(0, exponent + len(digits) - 1 - MAX_EMAX)
    numerator = Decimal((parts.sign, digits, exponent - shift))
    denominator = Decimal(source_count)
    if shift:
        denominator = Decimal((0, denominator.as_tuple().digits, -shift))
    return numerator / denominator


def _split_timedelta_share(
    value: np.timedelta64, pair_count: int, source_count: int
) -> np.timedelta64:
    # Python integers keep the product in range. Rebuild in the same unit so
    # coarse-resolution values can stay outside the nanosecond range.
    ticks = int(value.astype(np.int64))
    share = abs(ticks) * pair_count // source_count
    return np.array(-share if ticks < 0 else share, dtype=value.dtype)[()]


def _split_narrow_float_share(
    value: np.floating, pair_count: int, source_count: int
) -> np.floating:
    # Express the value in units of its dtype's smallest subnormal.
    info = np.finfo(value.dtype)
    tick_exponent = int(info.minexp - info.nmant)
    ticks = int(ldexp(abs(float(value)), -tick_exponent))
    numerator = ticks * pair_count

    # The exact share's magnitude determines how far apart representable
    # values are. Round once to that spacing, with ties to even.
    significand_bits = int(info.nmant) + 1
    shift = max(0, (numerator // source_count).bit_length() - significand_bits)
    units = round(Fraction(numerator, source_count << shift))
    return value.dtype.type(copysign(ldexp(units, tick_exponent + shift), value))


def _split_scalar_share(value, pair_count: int, source_count: int):
    """Scale an object or timedelta value by the target's member fraction."""
    # For floating-point shares, division by a ratio of at least one keeps
    # each finite component in range.
    if isinstance(value, np.floating | np.complexfloating):
        if (
            isinstance(value, np.floating)
            and value.dtype.itemsize < np.dtype(np.float64).itemsize
            and np.isfinite(value)
        ):
            return _split_narrow_float_share(value, pair_count, source_count)
        wide_float = np.result_type(value.real.dtype, np.float64).type
        divisor = wide_float(source_count) / wide_float(pair_count)
        return value.dtype.type(value / divisor)
    if isinstance(value, float | complex):
        return value / (source_count / pair_count)
    if isinstance(value, Decimal):
        return _split_decimal_share(value, pair_count, source_count)
    if isinstance(value, pd.Timedelta):
        return pd.Timedelta(
            _split_timedelta_share(value.asm8, pair_count, source_count)
        )
    if isinstance(value, np.timedelta64):
        return _split_timedelta_share(value, pair_count, source_count)
    if isinstance(value, timedelta):
        # Scale in integer microseconds and round the exact share to even at ties.
        microseconds = value // timedelta(microseconds=1)
        share = round(Fraction(microseconds * pair_count, source_count))
        return timedelta(microseconds=share)
    if isinstance(value, np.integer) and value.dtype.kind in "iu":
        value = int(value)
    return value * pair_count / source_count


def map_to_entity(
    entity_data: dict[str, MicroDataFrame],
    source_entity: str,
    target_entity: str,
    person_entity: str = "person",
    columns: Optional[list[str]] = None,
    values: Optional[np.ndarray] = None,
    how: str = "sum",
) -> MicroDataFrame | MicroSeries:
    """Map data from source entity to target entity using join keys.

    This is a generic entity mapping utility that handles:
    - Same entity mapping (returns as is)
    - Person to group entity mapping (aggregates values)
    - Group to person entity mapping (expands values)
    - Group to group entity mapping (links groups through their members)

    Args:
        entity_data: Dictionary mapping entity names to their MicroDataFrame data
        source_entity: The source entity name
        target_entity: The target entity name
        person_entity: The name of the person entity (default "person")
        columns: List of column names to map. If None, maps all columns
        values: Values to map in source-row order
        how: Aggregation method (default 'sum')
            - For person → group: 'sum' (aggregate), 'first' (take first value)
            - For group → person: 'project' (broadcast; the default 'sum' maps to
              it), 'divide' (split equally)
            - For group → group: 'sum', 'first', 'project', 'divide' (split
              equally among the source's members, each share going to the
              target group that member is in)

            Group → group 'divide' passes through a whole source value when a
            target holds all its members, subject to output dtype conversion.
            Integer and boolean columns return floats. A target holding some
            members gets their fraction of the source value. Split Decimal
            shares round under the caller's context. Split pandas and NumPy
            timedelta shares truncate toward zero in the column's unit or,
            for object columns, in the scalar's unit. Python timedelta
            shares round to the nearest microsecond, with ties to even.
            Finite narrow NumPy floats in object columns round each pair share
            to the nearest value in their scalar dtype, with ties to even.
            Complex shares divide by the ratio of source members to target
            members to keep finite shares in range.

            With the same valid links, the direct and person-level routes
            agree in exact arithmetic. Rounding per person can change the
            result. Floating-point shares can round or underflow, and target
            totals can round or overflow. Members with no target link keep
            their shares out of every target. Null source IDs and links
            contribute nothing.

    Returns:
        A weighted MicroSeries when passing values, or a MicroDataFrame
        when mapping columns.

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

    # Return a MicroSeries when the caller supplies values.
    return_series = values is not None

    # Handle values parameter - create a temporary column with the provided values
    if values is not None:
        if len(values) != len(source_df):
            raise ValueError(
                f"Length of values ({len(values)}) must match source entity length ({len(source_df)})"
            )
        # Create a temporary DataFrame with just ID columns and the values column
        id_cols = {col for col in source_df.columns if col.endswith("_id")}
        source_df = source_df[[col for col in id_cols]]
        source_df["__mapped_value"] = values
        columns = ["__mapped_value"]

    if columns:
        # Select only requested columns (keep all ID columns for joins)
        id_cols = {col for col in source_df.columns if col.endswith("_id")}
        cols_to_keep = list(set(columns) | id_cols)
        source_df = source_df[cols_to_keep]

    # Determine weight column for target entity
    target_weight = f"{target_entity}_weight"

    # Same entity - return as is
    if source_entity == target_entity:
        result = MicroDataFrame(source_df, weights=target_weight)
        if return_series:
            return result["__mapped_value"]
        return result

    # Get target data and key
    target_df = entity_data[target_entity]
    target_key = f"{target_entity}_id"

    # Person to group entity: aggregate person-level data to group level
    if source_entity == person_entity and target_entity != person_entity:
        # Check for both naming patterns: "entity_id" and "person_entity_id"
        person_target_key = f"{person_entity}_{target_entity}_id"
        join_key = (
            person_target_key if person_target_key in source_df.columns else target_key
        )

        if join_key in source_df.columns:
            # Get columns to aggregate (exclude ID and weight columns)
            id_cols = {col for col in source_df.columns if col.endswith("_id")}
            weight_cols = {col for col in source_df.columns if col.endswith("_weight")}
            agg_cols = [
                c
                for c in source_df.columns
                if c not in id_cols and c not in weight_cols
            ]

            # Group by join key and aggregate
            if how == "sum":
                aggregated = source_df.groupby(join_key, as_index=False)[agg_cols].sum()
            elif how == "first":
                aggregated = source_df.groupby(join_key, as_index=False)[
                    agg_cols
                ].first()
            else:
                raise ValueError(f"Unsupported aggregation method: {how}")

            # Rename join key to target key if needed
            if join_key != target_key:
                aggregated = aggregated.rename(columns={join_key: target_key})

            # Merge with target, preserving original order
            target_pd = pd.DataFrame(target_df)[[target_key, target_weight]]
            target_pd = target_pd.reset_index(drop=False)
            result = target_pd.merge(aggregated, on=target_key, how="left")

            # Sort back to original order
            result = (
                result.sort_values("index").drop("index", axis=1).reset_index(drop=True)
            )

            # Fill NaN with 0 for groups with no members in source entity
            result[agg_cols] = result[agg_cols].fillna(0)

            result_df = MicroDataFrame(result, weights=target_weight)
            if return_series:
                return result_df["__mapped_value"]
            return result_df

    # Group entity to person: expand group-level data to person level
    if source_entity != person_entity and target_entity == person_entity:
        # Default to 'project' (broadcast) for group -> person if 'sum' was provided
        if how == "sum":
            how = "project"

        source_key = f"{source_entity}_id"
        # Check for both naming patterns
        person_source_key = f"{person_entity}_{source_entity}_id"

        target_pd = pd.DataFrame(target_df)
        join_key = (
            person_source_key if person_source_key in target_pd.columns else source_key
        )

        if join_key in target_pd.columns:
            # Rename source key to match join key if needed
            if join_key != source_key and source_key in source_df.columns:
                source_df = source_df.rename(columns={source_key: join_key})

            result = target_pd.merge(source_df, on=join_key, how="left")

            # Handle divide operation
            if how == "divide":
                # Get columns to divide (exclude ID and weight columns)
                id_cols = {col for col in result.columns if col.endswith("_id")}
                weight_cols = {col for col in result.columns if col.endswith("_weight")}
                value_cols = [
                    c
                    for c in result.columns
                    if c not in id_cols and c not in weight_cols
                ]

                # Count members in each group
                group_counts = (
                    target_pd.groupby(join_key, as_index=False)
                    .size()
                    .rename(columns={"size": "__group_count"})
                )
                result = result.merge(group_counts, on=join_key, how="left")

                # Divide values by group count
                for col in value_cols:
                    result[col] = result[col] / result["__group_count"]

                result = result.drop(columns=["__group_count"])
            elif how not in ["project"]:
                raise ValueError(
                    f"Unsupported aggregation method for group->person: {how}. Use 'project' or 'divide'."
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
            person_link = person_df[
                [source_link_key, target_link_key]
            ].drop_duplicates()

            # Rename source key to match link key if needed
            source_df_copy = source_df.copy()
            if source_link_key != source_key and source_key in source_df_copy.columns:
                source_df_copy = source_df_copy.rename(
                    columns={source_key: source_link_key}
                )

            # Join source data with target key
            source_with_target = source_df_copy.merge(
                person_link, on=source_link_key, how="left"
            )

            # Aggregate to target level
            id_cols = {col for col in source_with_target.columns if col.endswith("_id")}
            weight_cols = {
                col for col in source_with_target.columns if col.endswith("_weight")
            }
            agg_cols = [
                c
                for c in source_with_target.columns
                if c not in id_cols and c not in weight_cols
            ]

            if how == "sum":
                aggregated = source_with_target.groupby(
                    target_link_key, as_index=False
                )[agg_cols].sum()
            elif how == "first":
                aggregated = source_with_target.groupby(
                    target_link_key, as_index=False
                )[agg_cols].first()
            elif how == "project":
                # Just take first value (broadcast to target groups)
                aggregated = source_with_target.groupby(
                    target_link_key, as_index=False
                )[agg_cols].first()
            elif how == "divide":
                # Split each source value equally among the source's members,
                # then give each target group the shares of the members it
                # holds. Each (source, target) row holds pair_count of the source's
                # source_count members. A member with no target link keeps
                # its share out of every target, and a source with no members
                # adds nothing. Rows with a null source or target id belong
                # to no group, so they drop out here, and every remaining row
                # has integer counts of at least 1.
                has_ids = (
                    source_with_target[source_link_key].notna()
                    & source_with_target[target_link_key].notna()
                )
                linked = source_with_target[has_ids]
                pair_keys = [source_link_key, target_link_key]
                pair_counts = (
                    person_df.groupby(pair_keys, observed=True)
                    .size()
                    .rename("__pair_count")
                    .reset_index()
                )
                source_counts = (
                    person_df.groupby(source_link_key, observed=True)
                    .size()
                    .rename("__source_count")
                    .reset_index()
                )
                # Look the counts up on a frame of keys alone, so no source
                # column can collide with the count names.
                counts = (
                    linked[pair_keys]
                    .merge(pair_counts, on=pair_keys, how="left")
                    .merge(source_counts, on=source_link_key, how="left")
                )
                source_n = pd.Series(
                    counts["__source_count"].to_numpy(), index=linked.index
                )
                pair_n = pd.Series(
                    counts["__pair_count"].to_numpy(), index=linked.index
                )

                # Copy whole shares before any output dtype conversion.
                # Compute each split share once per source and target pair.
                split = pair_n != source_n
                shares = linked[[target_link_key]].copy()
                for col in agg_cols:
                    values = linked[col]
                    if pd.api.types.is_object_dtype(
                        values.dtype
                    ) or pd.api.types.is_timedelta64_dtype(values.dtype):
                        present = (split & values.notna()).to_numpy()
                        array = values.to_numpy(copy=True)
                        array[present] = [
                            _split_scalar_share(value, pair, source)
                            for value, pair, source in zip(
                                array[present],
                                pair_n[present].tolist(),
                                source_n[present].tolist(),
                            )
                        ]
                        share = pd.Series(array, index=values.index, dtype=values.dtype)
                    else:
                        # The divisor is at least 1. Floating-point shares can
                        # round or underflow. Derive the division dtype even
                        # for whole shares so integers and booleans yield floats.
                        divisor = source_n[split] / pair_n[split]
                        share = values.astype(
                            (values.iloc[:0] / divisor.iloc[:0]).dtype
                        )
                        share.loc[split] = values[split] / divisor
                    shares[col] = share

                aggregated = shares.groupby(
                    target_link_key, as_index=False, observed=True
                )[agg_cols].sum()
            else:
                raise ValueError(f"Unsupported aggregation method: {how}")

            # Rename target link key to target key if needed
            if target_link_key != target_key:
                aggregated = aggregated.rename(columns={target_link_key: target_key})

            # Merge with target, preserving original order
            target_pd = pd.DataFrame(target_df)[[target_key, target_weight]]
            target_pd = target_pd.reset_index(drop=False)
            result = target_pd.merge(aggregated, on=target_key, how="left")

            # Sort back to original order
            result = (
                result.sort_values("index").drop("index", axis=1).reset_index(drop=True)
            )

            fill_values: dict[str, int | pd.Timedelta] = dict.fromkeys(agg_cols, 0)
            if how == "divide":
                for col in agg_cols:
                    column = result[col]
                    if pd.api.types.is_timedelta64_dtype(column.dtype):
                        fill_values[col] = pd.Timedelta(0)
                    elif pd.api.types.is_object_dtype(column.dtype) and any(
                        isinstance(value, np.timedelta64) for value in column
                    ):
                        # Pandas 2 can discard a NumPy timedelta's unit
                        # multiplier when fillna infers a timedelta dtype.
                        result[col] = column.where(column.notna(), 0)
                        del fill_values[col]
            result[agg_cols] = result[agg_cols].fillna(fill_values)

            result_df = MicroDataFrame(result, weights=target_weight)
            if return_series:
                return result_df["__mapped_value"]
            return result_df

    raise ValueError(f"Unsupported mapping from {source_entity} to {target_entity}")
