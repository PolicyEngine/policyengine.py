"""Region scoping strategies for geographic simulations.

Provides three concrete strategies for scoping datasets to sub-national regions:

1. RowFilterStrategy: Filters dataset rows where a household variable matches
   a specific value (e.g., US states by 'state_fips', US congressional districts
   by 'congressional_district_geoid').

2. WeightReplacementStrategy: Legacy strategy that replaces household weights from
   a pre-computed weight matrix resolved locally or from GCS.

3. RegionGroupStrategy: Scopes to the union of several RowFilterStrategy regions
   (e.g. multiple whole states) so one simulation covers the whole group. Used to
   segment a national run into parallel region-group runs.
"""

import logging
from abc import abstractmethod
from typing import Annotated, Literal, Optional, Union

import numpy as np
import pandas as pd
from microdf import MicroDataFrame
from pydantic import BaseModel, Discriminator, Field

from policyengine.utils.entity_utils import (
    HouseholdFilterValue,
    filter_dataset_by_household_ids,
    filter_dataset_by_household_variable,
    matching_household_ids,
)

logger = logging.getLogger(__name__)


class RegionScopingStrategy(BaseModel):
    """Base class for region scoping strategies.

    Subclasses implement apply() to scope a dataset's entity data
    to a specific sub-national region.
    """

    strategy_type: str

    @abstractmethod
    def apply(
        self,
        entity_data: dict[str, MicroDataFrame],
        group_entities: list[str],
        year: int,
    ) -> dict[str, MicroDataFrame]:
        """Apply the scoping strategy to entity data.

        Args:
            entity_data: Dict mapping entity names to their MicroDataFrames.
            group_entities: List of group entity names for this country.
            year: The simulation year (used for time-indexed weight matrices).

        Returns:
            A dict mapping entity names to scoped MicroDataFrames.
        """

    @property
    def cache_key(self) -> str:
        """Return a string key for deterministic simulation ID hashing."""
        return f"{self.strategy_type}:{self.model_dump_json()}"


class RowFilterStrategy(RegionScopingStrategy):
    """Scoping strategy that filters dataset rows by a household variable.

    Used for regions where we want to keep only households matching a
    specific variable value or any value in a list (e.g., the nine English
    regions). Additional filters must also match.
    """

    strategy_type: Literal["row_filter"] = "row_filter"
    variable_name: str
    variable_value: HouseholdFilterValue
    additional_filters: dict[str, HouseholdFilterValue] = Field(default_factory=dict)

    def apply(
        self,
        entity_data: dict[str, MicroDataFrame],
        group_entities: list[str],
        year: int,
    ) -> dict[str, MicroDataFrame]:
        return filter_dataset_by_household_variable(
            entity_data=entity_data,
            group_entities=group_entities,
            variable_name=self.variable_name,
            variable_value=self.variable_value,
            additional_filters=self.additional_filters,
        )

    @property
    def cache_key(self) -> str:
        filters = [
            (self.variable_name, self.variable_value),
            *self.additional_filters.items(),
        ]
        filter_key = ",".join(f"{name}={value}" for name, value in sorted(filters))
        return f"row_filter:{filter_key}"


class WeightReplacementStrategy(RegionScopingStrategy):
    """Scoping strategy that replaces household weights from a pre-computed matrix.

    Instead of removing households, this strategy keeps all households but
    replaces their weights with region-specific values from a locally cached
    or downloaded weight matrix.

    The weight matrix is an HDF5 file with shape (N_regions x N_households),
    where each row contains household weights for a specific region.
    A companion CSV maps region codes/names to row indices.
    """

    strategy_type: Literal["weight_replacement"] = "weight_replacement"
    weight_matrix_bucket: str
    weight_matrix_key: str
    lookup_csv_bucket: str
    lookup_csv_key: str
    region_code: str
    download_missing_assets: bool = True

    def apply(
        self,
        entity_data: dict[str, MicroDataFrame],
        group_entities: list[str],
        year: int,
    ) -> dict[str, MicroDataFrame]:
        from policyengine.data.uk_geography_assets import (
            UKGeographyAssetSpec,
            resolve_uk_geography_asset_paths,
        )

        paths = resolve_uk_geography_asset_paths(
            UKGeographyAssetSpec(
                geography_type="weight replacement",
                weight_matrix_filename=self.weight_matrix_key,
                lookup_csv_filename=self.lookup_csv_key,
                bucket=self.weight_matrix_bucket,
                weight_matrix_bucket=self.weight_matrix_bucket,
                lookup_csv_bucket=self.lookup_csv_bucket,
            ),
            download_missing_assets=self.download_missing_assets,
        )

        lookup_df = pd.read_csv(paths.lookup_csv_path)

        region_id = self._find_region_index(lookup_df, self.region_code)

        # Load weight matrix and extract weights for this region.
        # h5py is only needed here, so import lazily to keep
        # `from policyengine.core import ...` light.
        import h5py

        with h5py.File(paths.weight_matrix_path, "r") as f:
            weights = f[str(year)][...]

        region_weights = weights[region_id]

        # Validate weight row length matches household count
        household_df = pd.DataFrame(entity_data["household"]).copy()
        if len(region_weights) != len(household_df):
            raise ValueError(
                f"Weight matrix row length ({len(region_weights)}) does not match "
                f"household count ({len(household_df)}) for region '{self.region_code}'. "
                f"The weight matrix may be out of date."
            )

        # Replace household weights
        result = {}
        for entity_name, mdf in entity_data.items():
            df = pd.DataFrame(mdf).copy()
            if entity_name == "household":
                df.loc[:, "household_weight"] = region_weights
                result[entity_name] = MicroDataFrame(df, weights="household_weight")
            else:
                weight_col = f"{entity_name}_weight"
                if weight_col in df.columns:
                    # Map new household weights to sub-entities via their
                    # household membership. Build a mapping from household_id
                    # to new weight.
                    hh_ids = household_df["household_id"].values
                    weight_map = dict(zip(hh_ids, region_weights))

                    # Find the entity's household ID column
                    person_hh_col = self._find_household_id_column(df, entity_name)
                    if person_hh_col:
                        new_weights = np.array(
                            [
                                weight_map.get(hh_id, 0.0)
                                for hh_id in df[person_hh_col].values
                            ]
                        )
                        df.loc[:, weight_col] = new_weights

                result[entity_name] = MicroDataFrame(
                    df,
                    weights=(
                        f"{entity_name}_weight"
                        if f"{entity_name}_weight" in df.columns
                        else None
                    ),
                )

        return result

    @staticmethod
    def _find_region_index(lookup_df: pd.DataFrame, region_code: str) -> int:
        """Find the row index for a region in the lookup CSV.

        Searches by 'code' column first, then 'name' column.
        """
        if "code" in lookup_df.columns and region_code in lookup_df["code"].values:
            return lookup_df[lookup_df["code"] == region_code].index[0]
        if "name" in lookup_df.columns and region_code in lookup_df["name"].values:
            return lookup_df[lookup_df["name"] == region_code].index[0]
        raise ValueError(
            f"Region '{region_code}' not found in lookup CSV. "
            f"Available columns: {list(lookup_df.columns)}. "
            f"Searched 'code' and 'name' columns."
        )

    @staticmethod
    def _find_household_id_column(df: pd.DataFrame, entity_name: str) -> Optional[str]:
        """Find the column linking an entity to its household."""
        candidates = [
            "person_household_id",
            f"{entity_name}_household_id",
            "household_id",
        ]
        for col in candidates:
            if col in df.columns:
                return col
        return None

    @property
    def cache_key(self) -> str:
        return f"weight_replacement:{self.weight_matrix_key}:{self.region_code}"


class RegionGroupStrategy(RegionScopingStrategy):
    """Scope to the UNION of several row-filter regions in one simulation.

    Members are ordinary ``RowFilterStrategy`` regions (e.g. several whole
    states); their households are unioned at the household level and the sim
    runs once over that union. Because member regions never share households,
    the union is a disjoint concatenation — no household is counted twice.
    """

    strategy_type: Literal["region_group"] = "region_group"
    members: list[RowFilterStrategy] = Field(min_length=1)

    def apply(
        self,
        entity_data: dict[str, MicroDataFrame],
        group_entities: list[str],
        year: int,
    ) -> dict[str, MicroDataFrame]:
        keep_household_ids: set = set()
        for member in self.members:
            keep_household_ids |= matching_household_ids(
                entity_data,
                member.variable_name,
                member.variable_value,
                member.additional_filters,
            )
        return filter_dataset_by_household_ids(
            entity_data, group_entities, keep_household_ids
        )

    @property
    def cache_key(self) -> str:
        # Sorted so the key is independent of member order (deterministic
        # simulation-ID hashing).
        member_keys = sorted(member.cache_key for member in self.members)
        return "region_group:" + "|".join(member_keys)


ScopingStrategy = Annotated[
    Union[RowFilterStrategy, WeightReplacementStrategy, RegionGroupStrategy],
    Discriminator("strategy_type"),
]


def scoping_requested_columns(strategy: object) -> set[str]:
    """Return every household variable name referenced by a scoping strategy."""
    cols: set[str] = set()
    var_name = getattr(strategy, "variable_name", None)
    if isinstance(var_name, str) and var_name:
        cols.add(var_name)
    additional = getattr(strategy, "additional_filters", None)
    if isinstance(additional, dict):
        cols.update(str(k) for k in additional.keys() if k)
    members = getattr(strategy, "members", None)
    if isinstance(members, (list, tuple)):
        for member in members:
            cols.update(scoping_requested_columns(member))
    return cols


def normalize_enum_scoping_inputs(
    strategy: object,
    hh_df: pd.DataFrame,
    variables: dict,
    *,
    column_aliases: dict[str, str] | None = None,
) -> tuple[object, pd.DataFrame]:
    """Canonicalize enum household columns and filter values to member names.

    Ensures RowFilterStrategy and RegionGroupStrategy behave identically
    regardless of whether the frame or filter uses numeric ordinals, string
    member names, or mixed lists in any order.
    """
    if not isinstance(strategy, (RowFilterStrategy, RegionGroupStrategy)):
        return strategy, hh_df

    requested_cols = scoping_requested_columns(strategy)
    _geo_code_pad_widths: dict[str, int] = {
        "block_geoid": 15,
        "tract_geoid": 11,
        "county_fips": 5,
        "zip_code": 5,
        "zcta": 5,
        "place_fips": 5,
        "cbsa_code": 5,
        "puma": 5,
        "three_digit_zip_code": 3,
        "school_district": 7,
    }
    enum_cols: dict[str, object] = {}
    padded_code_cols: dict[str, int] = {}
    upper_code_cols: set[str] = set()
    for col in requested_cols:
        if col not in hh_df.columns:
            continue
        live_var = (column_aliases or {}).get(col, col)
        if live_var in _geo_code_pad_widths:
            padded_code_cols[col] = _geo_code_pad_widths[live_var]
            continue
        if live_var == "oa_code":
            upper_code_cols.add(col)
            continue
        if live_var not in variables:
            continue
        enum_cls = getattr(variables[live_var], "possible_values", None)
        if enum_cls is not None and hasattr(enum_cls, "_member_names_"):
            enum_cols[col] = enum_cls

    def _collect_filter_values(strat: object, target_col: str) -> list[object]:
        vals: list[object] = []
        if isinstance(strat, RowFilterStrategy):
            if strat.variable_name == target_col:
                v = strat.variable_value
                vals.extend(v if isinstance(v, list) else [v])
            if strat.additional_filters and target_col in strat.additional_filters:
                v = strat.additional_filters[target_col]
                vals.extend(v if isinstance(v, list) else [v])
        elif isinstance(strat, RegionGroupStrategy):
            for m in strat.members:
                vals.extend(_collect_filter_values(m, target_col))
        return vals

    def _is_state_qualified_puma_token(val: object) -> bool:
        if val is None or isinstance(val, bool):
            return False
        if isinstance(val, (float, np.floating)):
            if not np.isfinite(val) or not float(val).is_integer():
                return False
            s = str(int(val))
        elif isinstance(val, (int, np.integer)):
            s = str(int(val))
        elif isinstance(val, bytes):
            s = val.decode("utf-8").strip()
        else:
            s = str(val).strip()
        return s.isascii() and s.isdigit() and 6 <= len(s) <= 7

    state_qualified_puma_cols: set[str] = set()
    for col in list(padded_code_cols):
        live_var = (column_aliases or {}).get(col, col)
        if live_var == "puma":
            f_vals = _collect_filter_values(strategy, col)
            if f_vals and any(_is_state_qualified_puma_token(v) for v in f_vals):
                padded_code_cols[col] = 7
                state_qualified_puma_cols.add(col)

    if not enum_cols and not padded_code_cols and not upper_code_cols:
        return strategy, hh_df

    def _norm_padded_code(val: object, width: int) -> str:
        if val is None:
            return ""
        if isinstance(val, (float, np.floating)):
            if not np.isfinite(val):
                return ""
            s = str(int(val)) if float(val).is_integer() else str(val).strip()
        elif isinstance(val, (int, np.integer)) and not isinstance(val, bool):
            s = str(int(val))
        elif isinstance(val, bytes):
            s = val.decode("utf-8").strip()
        else:
            s = str(val).strip()
        if s and s.isascii() and s.isdigit():
            return "" if int(s) == 0 else s.zfill(width)
        return s

    def _norm_upper_code(val: object) -> str:
        if val is None:
            return ""
        if isinstance(val, (float, np.floating)) and not np.isfinite(val):
            return ""
        s = val.decode("utf-8").strip() if isinstance(val, bytes) else str(val).strip()
        return s.upper()

    def _norm_enum_value(val: object, enum_cls: object) -> str:
        names = list(enum_cls._member_names_)
        upper_to_name = {n.upper(): n for n in names}
        if val is None:
            return ""
        if isinstance(val, (int, np.integer)) and not isinstance(val, bool):
            idx = int(val)
            return names[idx] if 0 <= idx < len(names) else str(idx)
        if isinstance(val, (float, np.floating)):
            if not np.isfinite(val):
                return ""
            if float(val).is_integer():
                idx = int(val)
                return names[idx] if 0 <= idx < len(names) else str(idx)
            return str(val)
        if isinstance(val, bytes):
            s = val.decode("utf-8").strip()
        else:
            s = getattr(val, "name", str(val)).strip()
        return upper_to_name.get(s.upper(), s)

    present_state_prefixes_by_col: dict[str, list[str]] = {}

    def _norm_filter_value(col: str, val: object) -> object:
        if col in state_qualified_puma_cols:
            prefixes = present_state_prefixes_by_col.get(col, [])

            def _expand_puma_token(tok: object) -> list[str]:
                if _is_state_qualified_puma_token(tok):
                    return [_norm_padded_code(tok, 7)]
                p5 = _norm_padded_code(tok, 5)
                if p5 and len(p5) == 5 and p5.isascii() and p5.isdigit():
                    if prefixes:
                        return [f"{pfx}{p5}" for pfx in prefixes]
                    return [p5]
                return [_norm_padded_code(tok, 7)]

            if isinstance(val, list):
                expanded: list[str] = []
                for el in val:
                    for item in _expand_puma_token(el):
                        if item not in expanded:
                            expanded.append(item)
                return expanded
            expanded_single = _expand_puma_token(val)
            return expanded_single[0] if len(expanded_single) == 1 else expanded_single
        if col in padded_code_cols:
            w = padded_code_cols[col]
            if isinstance(val, list):
                return [_norm_padded_code(el, w) for el in val]
            return _norm_padded_code(val, w)
        if col in upper_code_cols:
            if isinstance(val, list):
                return [_norm_upper_code(el) for el in val]
            return _norm_upper_code(val)
        enum_cls = enum_cols.get(col)
        if enum_cls is None:
            return val
        if isinstance(val, list):
            return [_norm_enum_value(el, enum_cls) for el in val]
        return _norm_enum_value(val, enum_cls)

    norm_cols = set(enum_cols) | set(padded_code_cols) | upper_code_cols

    def _norm_strategy(strat: object) -> object:
        if isinstance(strat, RowFilterStrategy):
            updates: dict[str, object] = {}
            if strat.variable_name in norm_cols:
                updates["variable_value"] = _norm_filter_value(
                    strat.variable_name, strat.variable_value
                )
            if strat.additional_filters:
                new_add = {
                    k: _norm_filter_value(k, v)
                    for k, v in strat.additional_filters.items()
                }
                if new_add != strat.additional_filters:
                    updates["additional_filters"] = new_add
            return strat.model_copy(update=updates) if updates else strat
        if isinstance(strat, RegionGroupStrategy):
            return strat.model_copy(
                update={"members": [_norm_strategy(m) for m in strat.members]}
            )
        return strat

    hh_out = hh_df.copy()
    for col, enum_cls in enum_cols.items():
        raw_vals = hh_out[col].to_numpy(dtype=object, na_value=None).tolist()
        hh_out[col] = np.array(
            [_norm_enum_value(v, enum_cls) for v in raw_vals],
            dtype=object,
        )
    for col, width in padded_code_cols.items():
        raw_vals = hh_out[col].to_numpy(dtype=object, na_value=None).tolist()
        if col in state_qualified_puma_cols:
            sf_vals = (
                hh_out["state_fips"].to_numpy(dtype=object, na_value=None).tolist()
                if "state_fips" in hh_out.columns
                else [None] * len(raw_vals)
            )
            bg_vals = (
                hh_out["block_geoid"].to_numpy(dtype=object, na_value=None).tolist()
                if "block_geoid" in hh_out.columns
                else [None] * len(raw_vals)
            )
            qual_pumas: list[str] = []
            seen_prefixes: list[str] = []
            for p_raw, sf_raw, bg_raw in zip(raw_vals, sf_vals, bg_vals):
                p_norm = _norm_padded_code(p_raw, 5)
                if not p_norm:
                    qual_pumas.append("")
                elif len(p_norm) == 7 and p_norm.isascii() and p_norm.isdigit():
                    if p_norm[:2] not in seen_prefixes:
                        seen_prefixes.append(p_norm[:2])
                    qual_pumas.append(p_norm)
                elif len(p_norm) == 6 and p_norm.isascii() and p_norm.isdigit():
                    z7 = p_norm.zfill(7)
                    if z7[:2] not in seen_prefixes:
                        seen_prefixes.append(z7[:2])
                    qual_pumas.append(z7)
                elif len(p_norm) == 5 and p_norm.isascii() and p_norm.isdigit():
                    sf_prefix = ""
                    if sf_raw is not None and not isinstance(sf_raw, bool):
                        try:
                            sf_i = int(float(sf_raw))
                            if 1 <= sf_i <= 99:
                                sf_prefix = f"{sf_i:02d}"
                        except (TypeError, ValueError):
                            pass
                    if not sf_prefix and bg_raw is not None:
                        bg_s = (
                            bg_raw.decode("utf-8")
                            if isinstance(bg_raw, bytes)
                            else str(bg_raw)
                        ).strip()
                        if len(bg_s) >= 2 and bg_s[:2].isascii() and bg_s[:2].isdigit():
                            sf_prefix = bg_s[:2]
                    if sf_prefix not in seen_prefixes:
                        seen_prefixes.append(sf_prefix)
                    qual_pumas.append(f"{sf_prefix}{p_norm}" if sf_prefix else p_norm)
                else:
                    qual_pumas.append(p_norm)
            present_state_prefixes_by_col[col] = seen_prefixes
            hh_out[col] = np.array(qual_pumas, dtype=object)
        else:
            hh_out[col] = np.array(
                [_norm_padded_code(v, width) for v in raw_vals],
                dtype=object,
            )
    for col in upper_code_cols:
        raw_vals = hh_out[col].to_numpy(dtype=object, na_value=None).tolist()
        hh_out[col] = np.array(
            [_norm_upper_code(v) for v in raw_vals],
            dtype=object,
        )

    return _norm_strategy(strategy), hh_out
