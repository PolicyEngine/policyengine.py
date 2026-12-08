"""Shared utilities for entity relationship building and dataset filtering."""

import logging
from typing import Any, Iterable, Optional, Union

import numpy as np
import pandas as pd
from microdf import MicroDataFrame

logger = logging.getLogger(__name__)

HouseholdFilterValue = Union[str, int, float, list[Union[str, int, float]]]


def _str_id_key(val: Any) -> str:
    """Decode bytes/np.bytes_ to UTF-8 str for unmatched string-stage ID matching."""
    if isinstance(val, (bytes, bytearray, np.bytes_)):
        return val.decode("utf-8", errors="replace")
    return str(val)


def _normalize_id_key(val: Any) -> Any:
    """Normalize numeric/string entity IDs so '001', '1', 1, and 1.0 match."""
    if isinstance(val, (bytes, bytearray, np.bytes_)):
        val = val.decode("utf-8", errors="replace")
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
        try:
            f = float(s)
            if f.is_integer():
                return int(f)
        except ValueError:
            pass
        return s
    if isinstance(val, (int, np.integer)) and not isinstance(val, bool):
        return int(val)
    if isinstance(val, (float, np.floating)):
        return int(val) if float(val).is_integer() else float(val)
    try:
        return int(val)
    except (TypeError, ValueError):
        return str(val).strip()


def _match_id_positions(
    source_ids: Any, target_ids: Any, *, many_to_one: bool = False
) -> np.ndarray:
    """Match target IDs against source IDs: exact first, then unmatched str, then unmatched norm.

    When ``many_to_one=True`` (e.g. matching person foreign keys to group IDs),
    multiple target entries may map to the same source row as long as the
    matched source key is unique among all source rows or uniquely unclaimed.
    """
    src_list = (
        list(source_ids)
        if isinstance(source_ids, (list, tuple))
        else np.asarray(source_ids).tolist()
    )
    tgt_list = (
        list(target_ids)
        if isinstance(target_ids, (list, tuple))
        else np.asarray(target_ids).tolist()
    )
    src_idx = pd.Index(src_list)
    positions = (
        src_idx.get_indexer(tgt_list).copy()
        if src_idx.is_unique
        else np.full(len(tgt_list), -1, dtype=int)
    )
    if not (positions < 0).any():
        return positions
    used_src = set(positions[positions >= 0].tolist())
    rem_src = (
        list(range(len(src_list)))
        if many_to_one
        else [i for i in range(len(src_list)) if i not in used_src]
    )
    rem_tgt = [j for j, p in enumerate(positions.tolist()) if p < 0]
    if rem_src and rem_tgt:
        src_str_by_key: dict[str, list[int]] = {}
        for i in rem_src:
            src_str_by_key.setdefault(_str_id_key(src_list[i]), []).append(i)
        tgt_raw_by_str: dict[str, set] = {}
        if not many_to_one:
            for j in rem_tgt:
                v = tgt_list[j]
                tgt_raw_by_str.setdefault(_str_id_key(v), set()).add(v)
        for j in rem_tgt:
            s_val = _str_id_key(tgt_list[j])
            cands = src_str_by_key.get(s_val)
            if not cands:
                continue
            if many_to_one:
                if len(cands) == 1:
                    positions[j] = cands[0]
                else:
                    unclaimed = [i for i in cands if i not in used_src]
                    if len(unclaimed) == 1:
                        positions[j] = unclaimed[0]
            elif len(cands) == 1 and len(tgt_raw_by_str.get(s_val, ())) == 1:
                positions[j] = cands[0]
    if not (positions < 0).any():
        return positions
    used_src = set(positions[positions >= 0].tolist())
    rem_src = (
        list(range(len(src_list)))
        if many_to_one
        else [i for i in range(len(src_list)) if i not in used_src]
    )
    rem_tgt = [j for j, p in enumerate(positions.tolist()) if p < 0]
    if rem_src and rem_tgt:
        src_norm_by_key: dict = {}
        for i in rem_src:
            src_norm_by_key.setdefault(_normalize_id_key(src_list[i]), []).append(i)
        tgt_raw_by_norm: dict = {}
        if not many_to_one:
            for j in rem_tgt:
                v = tgt_list[j]
                tgt_raw_by_norm.setdefault(_normalize_id_key(v), set()).add(v)
        for j in rem_tgt:
            n_val = _normalize_id_key(tgt_list[j])
            cands = src_norm_by_key.get(n_val)
            if not cands:
                continue
            if many_to_one:
                if len(cands) == 1:
                    positions[j] = cands[0]
                else:
                    unclaimed = [i for i in cands if i not in used_src]
                    if len(unclaimed) == 1:
                        positions[j] = unclaimed[0]
            elif len(cands) == 1 and len(tgt_raw_by_norm.get(n_val, ())) == 1:
                positions[j] = cands[0]
    return positions


def _resolve_id_column(person_data: pd.DataFrame, entity_name: str) -> str:
    """Resolve the ID column name for a group entity in person data.

    Tries `person_{entity}_id` first (standard convention), falls back
    to `{entity}_id` (custom datasets).
    """
    prefixed = f"person_{entity_name}_id"
    bare = f"{entity_name}_id"
    if prefixed in person_data.columns:
        return prefixed
    if bare in person_data.columns:
        return bare
    raise ValueError(
        f"No ID column found for entity '{entity_name}'. "
        f"Tried '{prefixed}' and '{bare}'. "
        f"Available columns: {list(person_data.columns)}"
    )


def build_entity_relationships(
    person_data: pd.DataFrame,
    group_entities: list[str],
) -> pd.DataFrame:
    """Build a DataFrame mapping each person to their containing entities.

    Creates an explicit relationship map between persons and all specified
    group entity types. This enables filtering at any entity level while
    preserving the integrity of all related entities.

    Args:
        person_data: DataFrame of person-level data with ID columns.
        group_entities: List of group entity names (e.g., ["household", "tax_unit"]).

    Returns:
        A DataFrame with person_id and one {entity}_id column per group entity.
    """
    columns = {"person_id": person_data["person_id"].values}
    for entity in group_entities:
        id_col = _resolve_id_column(person_data, entity)
        columns[f"{entity}_id"] = person_data[id_col].values
    return pd.DataFrame(columns)


def _household_mask(
    household_data: pd.DataFrame,
    variable_name: str,
    variable_value: HouseholdFilterValue,
    additional_filters: Optional[dict[str, Union[str, int, float]]] = None,
):
    """Boolean mask matching one value or any value in a list.

    Local intermediate only — never crosses a function boundary — so no
    positional-alignment invariant leaks out (callers key on household_id).
    """
    if variable_name not in household_data.columns:
        raise ValueError(
            f"Variable '{variable_name}' not found in household data. "
            f"Available columns: {list(household_data.columns)}"
        )
    additional_filters = additional_filters or {}
    for extra_variable in additional_filters:
        if extra_variable not in household_data.columns:
            raise ValueError(
                f"Variable '{extra_variable}' not found in household data. "
                f"Available columns: {list(household_data.columns)}"
            )

    mask = _values_match(household_data[variable_name].values, variable_value)
    for extra_variable, extra_value in additional_filters.items():
        mask &= _values_match(household_data[extra_variable].values, extra_value)
    return mask


def matching_household_ids(
    entity_data: dict[str, MicroDataFrame],
    variable_name: str,
    variable_value: HouseholdFilterValue,
    additional_filters: Optional[dict[str, Union[str, int, float]]] = None,
) -> set:
    """Return the set of ``household_id`` values matching a household filter.

    This is the stable, order-proof boundary between "which households" and the
    entity cascade: the household selection is expressed as a set of household
    IDs, never a positional mask.
    """
    household_data = pd.DataFrame(entity_data["household"])
    mask = _household_mask(
        household_data, variable_name, variable_value, additional_filters
    )
    return set(household_data["household_id"].values[mask])


def _filter_dataset_by_household_ids_with_indices(
    entity_data: dict[str, MicroDataFrame],
    group_entities: list[str],
    keep_household_ids: Iterable,
) -> tuple[dict[str, MicroDataFrame], dict[str, list[int]]]:
    """Filter entities to the given households and also return kept row indices per entity."""
    keep_household_ids = set(keep_household_ids)
    # Guard the id-set entry point (direct callers and RegionGroupStrategy). The
    # single-variable wrapper guards earlier with a variable-specific message, so
    # this generic message is only surfaced when a caller passes an empty set.
    if len(keep_household_ids) == 0:
        raise ValueError("No households match the requested household id set.")

    person_data = pd.DataFrame(entity_data["person"])
    entity_rel = build_entity_relationships(person_data, group_entities)

    # Keep persons whose household is selected, matching foreign-key links with
    # format-tolerant many-to-one matching (e.g. "2" vs "0002") when a household
    # table is present.
    hh_df = (
        pd.DataFrame(entity_data["household"]) if "household" in entity_data else None
    )
    if hh_df is not None and "household_id" in hh_df.columns:
        hh_table_ids = hh_df["household_id"].to_numpy()
        kept_hh_pos = _match_id_positions(
            hh_table_ids, list(keep_household_ids), many_to_one=True
        )
        kept_hh_idx_set = {int(p) for p in kept_hh_pos.tolist() if p >= 0}
        p_hh_pos = _match_id_positions(
            hh_table_ids, entity_rel["household_id"].to_numpy(), many_to_one=True
        )
        person_mask = pd.Series(
            [int(p) in kept_hh_idx_set for p in p_hh_pos.tolist()],
            index=entity_rel.index,
        )
    else:
        keep_list = list(keep_household_ids)
        p_hh_pos = _match_id_positions(
            keep_list, entity_rel["household_id"].to_numpy(), many_to_one=True
        )
        person_mask = pd.Series(p_hh_pos >= 0, index=entity_rel.index)
    person_mask_arr = person_mask.to_numpy()

    result = {}
    kept_indices: dict[str, list[int]] = {}
    for entity_name, mdf in entity_data.items():
        df = pd.DataFrame(mdf)
        id_col = f"{entity_name}_id"
        if entity_name == "person":
            kept_idx = np.flatnonzero(person_mask_arr).tolist()
            filtered_df = df.iloc[kept_idx]
        elif entity_name in group_entities and id_col in df.columns:
            # Match on the FULL entity_rel before applying person_mask so exact
            # matches on unselected households still disambiguate format drift.
            full_e_pos = (
                p_hh_pos
                if (
                    entity_name == "household"
                    and hh_df is not None
                    and "household_id" in hh_df.columns
                )
                else _match_id_positions(
                    df[id_col].to_numpy(),
                    entity_rel[f"{entity_name}_id"].to_numpy(),
                    many_to_one=True,
                )
            )
            e_pos = full_e_pos[person_mask_arr]
            kept_idx = sorted({int(p) for p in e_pos.tolist() if p >= 0})
            filtered_df = df.iloc[kept_idx]
        else:
            if entity_name != "person":
                logger.warning(
                    "Entity '%s' not in filtered_ids or missing '%s' column; "
                    "passing through unfiltered.",
                    entity_name,
                    id_col,
                )
            kept_idx = list(range(len(df)))
            filtered_df = df

        kept_indices[entity_name] = kept_idx
        weight_col = f"{entity_name}_weight"
        weights = weight_col if weight_col in filtered_df.columns else None
        result[entity_name] = MicroDataFrame(
            filtered_df.reset_index(drop=True),
            weights=weights,
        )

    return result, kept_indices


def filter_dataset_by_household_ids(
    entity_data: dict[str, MicroDataFrame],
    group_entities: list[str],
    keep_household_ids: Iterable,
) -> dict[str, MicroDataFrame]:
    """Filter every entity to the given households, cascading to persons and
    all group entities.

    The selection is keyed on the stable ``household_id`` value (a household
    table primary key), so it is independent of row order. Both the single-value
    filter and the multi-region (union) group strategy funnel through here, so
    the cascade lives in exactly one place.
    """
    result, _ = _filter_dataset_by_household_ids_with_indices(
        entity_data, group_entities, keep_household_ids
    )
    return result


def filter_dataset_by_household_variable(
    entity_data: dict[str, MicroDataFrame],
    group_entities: list[str],
    variable_name: str,
    variable_value: HouseholdFilterValue,
    additional_filters: Optional[dict[str, Union[str, int, float]]] = None,
) -> dict[str, MicroDataFrame]:
    """Filter dataset entities to only include households matching variables.

    Thin wrapper composing :func:`matching_household_ids` (which households) with
    :func:`filter_dataset_by_household_ids` (the entity cascade). Public behavior
    is unchanged.

    Args:
        entity_data: Dict mapping entity names to their MicroDataFrames
                     (from YearData.entity_data).
        group_entities: List of group entity names for this country.
        variable_name: The household-level variable to filter on.
        variable_value: One value or a list of allowed values. String values
                        match both str and bytes encoding.
        additional_filters: Optional household-level filters that must also
                            match, keyed by variable name.

    Returns:
        A dict mapping entity names to filtered MicroDataFrames.

    Raises:
        ValueError: If variable_name is not found or no households match.
    """
    keep_household_ids = matching_household_ids(
        entity_data, variable_name, variable_value, additional_filters
    )
    # Variable-specific message (asserted by tests and referenced by a documented
    # incident); raised here before the generic id-set guard is ever reached.
    if len(keep_household_ids) == 0:
        raise ValueError(
            f"No households found matching {variable_name}={variable_value}"
        )
    return filter_dataset_by_household_ids(
        entity_data, group_entities, keep_household_ids
    )


def _values_match(values, expected: HouseholdFilterValue):
    if isinstance(expected, list):
        allowed = [
            *expected,
            *(value.encode() for value in expected if isinstance(value, str)),
        ]
        return pd.Series(values).isin(allowed).to_numpy(copy=True)
    if isinstance(expected, str):
        return (values == expected) | (values == expected.encode())
    return values == expected
