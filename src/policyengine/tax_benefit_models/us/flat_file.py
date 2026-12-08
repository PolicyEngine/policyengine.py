"""Validate person-level flat files and run them through the bundled US model."""

import logging
from enum import Enum
from numbers import Number
from typing import Optional, Union

import numpy as np
import pandas as pd
from policyengine_core import periods

from policyengine.countries.us.data import US_STATE_FIPS
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)

from .model import us_latest
from .spm import SPMSelection, resolve_spm_selection

__all__ = ["flat_file_microsimulation", "prepare_flat_file"]

GROUP_ENTITIES = ("household", "tax_unit", "spm_unit", "family", "marital_unit")
ID_VARIABLES = frozenset(
    {
        "person_id",
        *(f"{group}_id" for group in GROUP_ENTITIES),
        *(f"person_{group}_id" for group in GROUP_ENTITIES),
    }
)
STATE_LABELS = ("state_code", "state_code_str", "state_name")
# Household geography and residence-based lookups. Child-care provider rate
# areas can describe a different location, even when their formulas use
# household county as the default.
LOCAL_GEOGRAPHY = (
    "ami",
    "average_home_energy_use_in_state",
    "block_geoid",
    "ca_tanf_region1",
    "cbsa_code",
    "congressional_district_geoid",
    "county",
    "county_fips",
    "county_str",
    "ct_tfa_region",
    "hud_extremely_low_income_limit",
    "hud_fair_market_rent",
    "hud_low_income_limit",
    "hud_utility_allowance",
    "hud_very_low_income_limit",
    "il_aabd_area",
    "il_dhs_csfp_county_eligible",
    "il_tanf_county_group",
    "in_ala",
    "in_cc",
    "in_denver",
    "in_harris_county_tx",
    "in_la",
    "in_marin",
    "in_multnomah_county_or",
    "in_ny_mctd_zone_2",
    "in_nyc",
    "in_oc",
    "in_riv",
    "in_san_francisco",
    "in_sbd",
    "in_scc",
    "in_smc",
    "in_wilmington",
    "in_yonkers",
    "is_in_snap_abawd_waived_area",
    "is_on_tribal_land",
    "is_rural",
    "ks_dcf_csfp_county_eligible",
    "ks_tanf_county_group",
    "lcbp_age_0",
    "ma_dese_csfp_county_eligible",
    "md_applicable_local_tax_rate",
    "medicaid_rating_area",
    "pa_ccw_stepparent_county_group",
    "pa_tanf_county_group",
    "pha_payment_standard",
    "place_fips",
    "puma",
    "safmr_used_for_hcv",
    "slcsp_age_0",
    "slcsp_rating_area",
    "slcsp_rating_area_default",
    "slcsp_rating_area_la_county",
    "sldl",
    "sldu",
    "small_area_fair_market_rent",
    "snap_utility_region",
    "snap_utility_region_str",
    "spm_unit_geographic_adjustment",
    "three_digit_zip_code",
    "tract_geoid",
    "va_ccsp_locality_group",
    "va_medicaid_lifc_locality_group",
    "vtd",
    "zcta",
    "zip_code",
    "zip_code_payment_standard",
)
# What the model derives from the state. A stored value hides the formula, so
# these never reach a run. The model names its in-state flags by postal code.
DERIVED_FROM_STATE = frozenset(
    {
        "first_county_in_state",
        "is_snap_abawd_hr1_in_effect",
        "is_snap_abawd_in_good_faith_exemption_window",
        "medicaid_ssi_recipient_state_classification",
        "snap_region",
        "snap_region_str",
        "snap_state_using_standard_utility_allowance",
        "spm_unit_state_fips",
        "state_group",
        "state_group_str",
        "state_has_universal_free_school_meals",
        "tax_unit_state",
        "taxsim_state",
        *US_STATE_FIPS,
    }
)
COUNTY_FIPS_LENGTH = 5
GEOID_LENGTHS = {
    "block_geoid": 15,
    "county_fips": COUNTY_FIPS_LENGTH,
    "tract_geoid": 11,
}
LOCATION_LABELS = (*STATE_LABELS, "county", "county_str")
LOCATION_CODES = {
    **GEOID_LENGTHS,
    "congressional_district_geoid": 4,
    "zip_code": 5,
}
RECORDED_LOCATIONS = (
    "state_fips",
    *LOCATION_CODES,
    "cbsa_code",
    "place_fips",
    "puma",
    "sldl",
    "sldu",
    "three_digit_zip_code",
    "vtd",
    "zcta",
)
ETERNITY = "ETERNITY"
ANNUAL_INPUTS = {"age", *LOCATION_LABELS, *RECORDED_LOCATIONS}
POSTAL_BY_FIPS = {fips: postal for postal, fips in US_STATE_FIPS.items()}
LISTED_COLUMNS = 10


def _variable_of(column: str) -> str:
    """The variable a ``variable__period`` column belongs to."""
    return column.split("__", 1)[0]


def _columns_of(frame: pd.DataFrame, name: str) -> list[str]:
    return [column for column in frame.columns if _variable_of(column) == name]


def _id_columns(frame: pd.DataFrame, name: str, year: int) -> list[str]:
    """Prefer IDs for the requested year, then undated IDs."""
    preferred = {f"{name}__{year}": 0, f"{name}__{ETERNITY}": 1}
    return sorted(_columns_of(frame, name), key=lambda c: (preferred.get(c, 2), c))


def _year_of(column: str) -> int:
    """The year of a column validated as an annual input."""
    return int(column.split("__", 1)[1])


def _value_at(frame: pd.DataFrame, name: str, year: int) -> Optional[pd.Series]:
    """The column of ``name`` that a run in ``year`` reads, carried forward."""
    readable = [
        column for column in _columns_of(frame, name) if _year_of(column) <= year
    ]
    return frame[max(readable, key=_year_of)] if readable else None


def _with_periods(
    people: pd.DataFrame, year: int, variables, group_roles: set[str]
) -> pd.DataFrame:
    """Name input columns without changing the periods the loader will see."""
    eternal = periods.period(ETERNITY)
    seen = set()
    used_roles = set()
    positions = []
    headers = []
    for position, column in enumerate(people.columns):
        name, separator, suffix = column.partition("__")
        if column == "role":
            key = ("role", None)
            header = column
        else:
            # The loader reads the first role column for each group entity.
            if name in used_roles:
                continue
            suffix = suffix if separator else str(year)
            try:
                period = periods.period(suffix)
            except ValueError as error:
                raise ValueError(f"{column} has an invalid period.") from error
            if name in ANNUAL_INPUTS or (
                name in ID_VARIABLES and period.unit != periods.ETERNITY
            ):
                if period.unit != periods.YEAR or period != period.this_year:
                    raise ValueError(f"{column} needs a calendar-year period.")
            if (
                name in group_roles
                or variables[name].definition_period == periods.ETERNITY
            ):
                suffix = ETERNITY
                stored = eternal
                if name in group_roles:
                    used_roles.add(name)
            else:
                # Core storage aliases a twelve-month span to a year. Keep the
                # original header when that changes how the loader sets the input.
                short = str(period)
                try:
                    stored = periods.period(short)
                except ValueError:
                    stored = period
                else:
                    if stored == period:
                        suffix = short
            key = (name, stored)
            header = f"{name}__{suffix}"
        if key in seen:
            raise ValueError(
                f"The file gives {header} more than once. Keep one column "
                "for each variable and period."
            )
        seen.add(key)
        positions.append(position)
        headers.append(header)
    return people.iloc[:, positions].set_axis(headers, axis="columns")


def _without_unknown_columns(
    frame: pd.DataFrame, variables, group_roles: set[str]
) -> pd.DataFrame:
    """Drop columns the model cannot read, and say so."""
    unknown = [
        column
        for column in frame.columns
        if column != "role"
        and _variable_of(str(column)) not in group_roles
        and _variable_of(str(column)) not in variables
    ]
    if unknown:
        listed = ", ".join(map(str, unknown[:LISTED_COLUMNS]))
        more = len(unknown) - LISTED_COLUMNS
        logging.warning(
            f"The run ignores {len(unknown)} column(s) that name no PolicyEngine "
            f"variable: {listed}{f' and {more} more' if more > 0 else ''}."
        )
    return frame.drop(columns=unknown)


def _id_values(values: pd.Series, column: str, model_dtype) -> pd.Series:
    """Preserve only numeric IDs the model can store exactly."""
    dtype = np.dtype(model_dtype)
    bounds = np.iinfo(dtype) if dtype.kind in "iu" else np.finfo(dtype)
    smallest, largest = int(bounds.min), int(bounds.max)
    exact_limit = (
        f"integers through ±{1 << (bounds.nmant + 1):,} are all exact"
        if dtype.kind == "f"
        else f"{smallest:,} through {largest:,}"
    )
    if values.isna().any():
        raise ValueError(f"{column} has blanks. Every row needs one.")
    integers = []
    for value in values.array:
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"{column} has blanks. Every row needs one.")
        if isinstance(value, (bool, np.bool_, str, bytes)):
            raise ValueError(
                f"{column} has text or Boolean IDs. Use numeric IDs with ngroup()."
            )
        if not isinstance(value, Number) or isinstance(
            value, (complex, np.complexfloating)
        ):
            raise ValueError(f"{column} needs whole numbers for numeric IDs.")
        try:
            integer = int(value)
        except (ValueError, OverflowError) as error:
            raise ValueError(
                f"{column} needs finite whole numbers for numeric IDs."
            ) from error
        if integer != value:
            raise ValueError(f"{column} needs whole numbers for numeric IDs.")
        if not smallest <= integer <= largest or int(dtype.type(integer)) != integer:
            raise ValueError(
                f"{column} holds an ID too large or imprecise for {dtype} "
                f"({exact_limit}). Renumber with ngroup() as shown in the guide."
            )
        integers.append(integer)
    return pd.Series(np.array(integers, dtype=dtype), index=values.index)


def _read_ids(frame: pd.DataFrame, name: str, year: int, dtype) -> Optional[pd.Series]:
    columns = _id_columns(frame, name, year)
    if not columns:
        return None
    ids = _id_values(frame[columns[0]], columns[0], dtype)
    for column in columns[1:]:
        other = _id_values(frame[column], column, dtype)
        if not np.array_equal(ids, other):
            raise ValueError(f"{name} must stay the same across periods ({column}).")
    return ids


def _in_file_order(ids: pd.Series) -> pd.Series:
    """Number groups in the order the file first names them.

    The loader sorts groups by membership ID. Numbering memberships this way
    makes results follow each group's first appearance in the file.
    """
    return pd.Series(pd.factorize(ids)[0], index=ids.index)


def _with_person_level_ids(
    frame: pd.DataFrame, year: int, years: set[int], variables
) -> pd.DataFrame:
    """Write fixed numeric IDs and first-appearance membership codes."""
    persons = _read_ids(frame, "person_id", year, variables["person_id"].dtype)
    if persons is None:
        persons = pd.Series(
            np.arange(len(frame), dtype=variables["person_id"].dtype), index=frame.index
        )
    if persons.duplicated().any():
        raise ValueError("person_id repeats. A flat file holds one row per person.")

    identifiers = {"person_id": persons}
    for group in GROUP_ENTITIES:
        name, alias = f"{group}_id", f"person_{group}_id"
        dtype = variables[name].dtype
        ids = _read_ids(frame, name, year, dtype)
        aliases = _read_ids(frame, alias, year, dtype)
        if ids is None and aliases is None:
            raise ValueError(f"The file has no {name}. Give every person a {name}.")
        if ids is None:
            ids = aliases
        membership = _in_file_order(ids)
        if aliases is not None and not np.array_equal(
            _in_file_order(aliases), membership
        ):
            raise ValueError(f"{name} and {alias} disagree on group membership.")
        identifiers[name] = ids
        identifiers[alias] = membership

    frame = frame.drop(
        columns=[col for col in frame if _variable_of(col) in ID_VARIABLES]
    )
    return frame.assign(
        **{
            f"{name}__{y}": values
            for y in sorted(years)
            for name, values in identifiers.items()
        }
    )


def _require_group_containment(frame: pd.DataFrame, year: int, group_entities) -> None:
    for entity in group_entities:
        ids = frame[f"person_{entity.key}_id__{year}"]
        for container in entity.containing_entities:
            parents = frame[f"person_{container}_id__{year}"]
            if parents.groupby(ids, sort=False).nunique().gt(1).any():
                raise ValueError(
                    f"Some {entity.key}_id values span several {container} groups. "
                    f"Each {entity.key} must belong to one {container}."
                )


def _require_group_values_agree(frame: pd.DataFrame, year: int, variables) -> None:
    """Refuse groups whose rows disagree on a value Core takes from one member."""
    for column in frame:
        name = _variable_of(column)
        variable = variables.get(name)
        if variable is None or name in ID_VARIABLES or variable.entity.is_person:
            continue
        group = variable.entity.key
        ids = frame[f"person_{group}_id__{year}"]
        values = frame[column]
        if variable.dtype == object:
            values = values.astype(str)
        if values.groupby(ids, sort=False).nunique(dropna=False).gt(1).any():
            raise ValueError(
                f"The rows of one {group} disagree on {column}, which holds one "
                f"value per {group}. Give each person the {group}'s value."
            )


def _parsed_booleans(values: pd.Series, column: str) -> pd.Series:
    tokens = {"true": True, "false": False, "1": True, "0": False}

    def parse(value):
        if isinstance(value, str):
            token = value.strip().lower()
            if token in tokens:
                return tokens[token]
        elif isinstance(value, (bool, np.bool_, int, np.integer, float, np.floating)):
            if value in (0, 1):
                return bool(value)
        raise ValueError(
            f"{column} needs a Boolean true, false, 1 or 0, got {value!r}."
        )

    return values.map(parse)


def _plain_enum_values(values: pd.Series, column: str, enum) -> np.ndarray:
    """Use plain names or a native integer array of valid member indices."""
    array = np.asarray(values)
    if array.dtype.kind in "iu":
        if ((array < 0) | (array >= len(enum))).any():
            raise ValueError(f"{column} holds an invalid {enum.__name__} index.")
    elif array.dtype.kind == "O" and any(
        isinstance(value, (int, np.integer)) for value in array
    ):
        raise ValueError(
            f"{column} has enum indices in an object column. Use member names or an integer column."
        )
    return array


def _with_plain_inputs(frame: pd.DataFrame, variables) -> pd.DataFrame:
    updates = {}
    for column in frame:
        values = frame[column]
        if values.dtype.kind == "O" and any(
            isinstance(value, Enum) for value in values.array
        ):
            raise ValueError(f"{column} holds an Enum member. Supply its name as text.")
        variable = variables.get(_variable_of(column))
        if variable is None:
            continue
        if variable.value_type is bool:
            updates[column] = _parsed_booleans(values, column)
        elif getattr(variable, "possible_values", None) is not None:
            updates[column] = _plain_enum_values(
                values, column, variable.possible_values
            )
    return frame.assign(**updates)


def _code_text(value, name: str, length: int) -> str:
    """Restore leading zeros when a CSV reader interpreted a code as a number."""
    if pd.isna(value):
        return ""
    if isinstance(value, bytes):
        value = value.decode()
    if isinstance(value, (float, np.floating)) and float(value).is_integer():
        value = int(value)
    text = str(value).strip()
    if not text or (name == "zip_code" and text == "UNKNOWN"):
        return text
    if not text.isascii() or not text.isdecimal() or len(text) > length:
        raise ValueError(f"{name} holds {value!r}, which is not a {length}-digit code.")
    return text.zfill(length)


def _county_text(value) -> str:
    return _code_text(value, "county_fips", COUNTY_FIPS_LENGTH)


def _warn_unknown_county_fips(frame: pd.DataFrame) -> None:
    """Warn about nonblank FIPS codes absent from the model's lookup."""
    from policyengine_us.tools.geography.county_helpers import load_county_fips_dataset

    held = set().union(
        *(frame[column].unique() for column in _columns_of(frame, "county_fips"))
    ) - {""}
    if not held:
        return
    unknown = held - set(load_county_fips_dataset()["county_fips"])
    if unknown:
        logging.warning(
            f"county_fips holds {len(unknown)} code(s) that name no county, such as "
            f"{min(unknown)}. The county formula uses the first county in the state "
            "when it resolves an unmatched FIPS."
        )


def _state_fips(state: Union[str, int]) -> int:
    """Read a postal code or a FIPS code as a FIPS code."""
    if isinstance(state, str):
        state = state.strip().upper()
        if state in US_STATE_FIPS:
            return US_STATE_FIPS[state]
        if state.isascii() and state.isdecimal() and len(state) <= 2:
            state = int(state)
    if not isinstance(state, bool | np.bool_) and state in POSTAL_BY_FIPS:
        return int(state)
    raise ValueError(f"{state!r} is neither a state postal code nor a state FIPS code.")


def _input_years(frame: pd.DataFrame, year: int) -> set[int]:
    """Collect the requested year and every year the dated inputs touch."""
    years = {year}
    for column in frame:
        if column == "role":
            continue
        period = periods.period(column.split("__", 1)[1])
        if period.unit != periods.ETERNITY:
            years.update(range(period.start.year, period.stop.year + 1))
    return years


def _in_state(frame: pd.DataFrame, fips: int, years: set[int]) -> pd.DataFrame:
    """Move every household to one state, in every year the file holds."""
    frame = frame.drop(
        columns=[
            column
            for column in frame.columns
            if _variable_of(column) in {*STATE_LABELS, *LOCAL_GEOGRAPHY}
        ]
    )
    return frame.assign(**{f"state_fips__{year}": fips for year in sorted(years)})


def _named_state(name: str, values: pd.Series) -> pd.Series:
    """Read state prefixes from FIPS codes and GEOIDs."""
    if name == "congressional_district_geoid":
        states = values.floordiv(100)
    else:
        states = pd.to_numeric(values.str[:2], errors="coerce")
    return states.where(states > 0)


def _with_recorded_geography(
    frame: pd.DataFrame, year: int, years: set[int]
) -> pd.DataFrame:
    """Require one location per household and carry it to every covered year."""
    labels = [column for column in frame if _variable_of(column) in LOCATION_LABELS]
    if labels:
        raise ValueError(
            f"Recorded geography cannot use {', '.join(labels)}. "
            "Supply state_fips and, if available, county_fips."
        )

    for column in _columns_of(frame, "state_fips"):
        try:
            frame[column] = frame[column].map(_state_fips)
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid state_fips in {column}: {error}") from error
    state = _value_at(frame, "state_fips", year)
    if state is None:
        raise ValueError(
            f"The file has no state_fips for {year}, so every household would run "
            "as California. Add the column, or pass state= to run in one state."
        )

    locations = {}
    for name in RECORDED_LOCATIONS:
        columns = _columns_of(frame, name)
        if not columns:
            continue
        for column in columns:
            if name == "county_fips":
                frame[column] = frame[column].map(_county_text)
            elif name in LOCATION_CODES:
                frame[column] = frame[column].map(
                    lambda value: _code_text(value, name, LOCATION_CODES[name])
                )
                if name == "congressional_district_geoid":
                    frame[column] = frame[column].replace("", "0").astype(int)
        stored = _value_at(frame, name, year)
        if stored is None:
            stored = frame[min(columns, key=_year_of)]
        # The other location codes store text as supplied. Compare their
        # string representations just as we do for other object inputs.
        text_code = name not in {"state_fips", "congressional_district_geoid"}
        reference = stored.astype(str) if text_code else stored
        for column in columns:
            if column == stored.name:
                continue
            values = frame[column].astype(str) if text_code else frame[column]
            if not values.equals(reference):
                raise ValueError(
                    f"{name} must stay the same across periods ({column})."
                )
        if name in GEOID_LENGTHS or name == "congressional_district_geoid":
            named = _named_state(name, stored)
            if (named.notna() & named.ne(state)).any():
                raise ValueError(
                    f"Some rows hold a {name} outside their state_fips. "
                    "Correct them, or pass state= to clear household location inputs."
                )
        locations.update({f"{name}__{y}": stored for y in sorted(years)})
    return frame.assign(**locations)


def prepare_flat_file(
    people: pd.DataFrame,
    *,
    year: int,
    state: Optional[Union[str, int]] = None,
) -> pd.DataFrame:
    """Validate person-level inputs and write a new frame for the US model.

    Each row needs age and numeric household, tax unit, SPM unit, family and
    marital unit IDs. Person IDs are optional. Undated columns use `year`,
    and permanent model inputs use `ETERNITY`.

    With recorded geography, give each household a fixed `state_fips` and
    optionally `county_fips` and other location codes. Pass a postal or FIPS
    code as `state` to assign every household to that state and clear their
    recorded locations. Both modes clear state-derived inputs.
    """
    from policyengine_us.system import system

    fips = None if state is None else _state_fips(state)
    return _prepare_flat_file(people, year, fips, system)


def _prepare_flat_file(
    people: pd.DataFrame, year: int, fips: Optional[int], system
) -> pd.DataFrame:
    if people.empty:
        raise ValueError("The file has no rows.")
    variables = system.variables
    group_roles = {
        f"{system.person_entity.key}_{entity.key}_role"
        for entity in system.group_entities
    }
    frame = _without_unknown_columns(people, variables, group_roles)
    frame = _with_periods(frame, year, variables, group_roles)
    years = _input_years(frame, year)
    if fips is not None:
        frame = _in_state(frame, fips, years)
    dropped = [column for column in frame if _variable_of(column) in DERIVED_FROM_STATE]
    if dropped:
        logging.warning(
            "The run ignores supplied state-derived inputs: %s.",
            ", ".join(sorted({_variable_of(column) for column in dropped})),
        )
        frame = frame.drop(columns=dropped)
    frame = _with_plain_inputs(frame, variables)
    if _value_at(frame, "age", year) is None:
        raise ValueError(
            f"The file has no age for {year}, so everyone would run as a 40-year-old."
        )
    for column in _columns_of(frame, "age"):
        ages = pd.to_numeric(frame[column], errors="coerce")
        if not np.isfinite(ages).fillna(False).all():
            raise ValueError(f"{column} needs a finite age for every person.")
    if fips is None:
        frame = _with_recorded_geography(frame, year, years)
        _warn_unknown_county_fips(frame)
    else:
        kept = sorted(
            {
                name
                for column in frame
                if (name := _variable_of(column)) in variables
                and (variables[name].module_name or "").split(".")[0] == "gov"
            }
        )
        if kept:
            logging.warning(
                "State assignment kept government program inputs that can override model formulas: %s.",
                ", ".join(kept),
            )
    frame = _with_person_level_ids(frame, year, years, variables)
    _require_group_containment(frame, year, system.group_entities)
    _require_group_values_agree(frame, year, variables)
    return frame


def flat_file_microsimulation(
    people: pd.DataFrame,
    *,
    year: int,
    state: Optional[Union[str, int]] = None,
    spm: Optional[Union[SPMSelection, dict[str, object]]] = None,
    **kwargs,
):
    """Build a bundled US Microsimulation over a researcher's flat file.

    Pass the DataFrame and geography described by `prepare_flat_file`.
    Preparation uses the explicit `tax_benefit_system` if supplied, or the
    base US registry. Register custom input variables on an explicit system
    before calling this helper. Extra arguments, including `reform`, go to
    the US Microsimulation constructor.

    After state assignment, pass `spm={"geography_kind": "national"}` to
    calculate national SPM thresholds. The simulation's `policyengine_bundle`
    records the input year, assigned state and resolved SPM selection.
    """
    from policyengine_core.data import Dataset
    from policyengine_us import Microsimulation
    from policyengine_us.system import system

    if "dataset" in kwargs:
        raise ValueError("flat_file_microsimulation builds its dataset from `people`.")

    class FlatFileMicrosimulation(Microsimulation):
        def build_from_populations(self, populations):
            super().build_from_populations(populations)
            # The county formula otherwise reuses the most recent cached county.
            self.get_holder("county")._do_not_store = True

    active_system = kwargs.get("tax_benefit_system")
    fips = None if state is None else _state_fips(state)
    prepared = _prepare_flat_file(
        people, year, fips, system if active_system is None else active_system
    )
    microsim = FlatFileMicrosimulation(
        dataset=Dataset.from_dataframe(prepared, year),
        spm=resolve_spm_selection(spm),
        **kwargs,
    )
    microsim.policyengine_bundle = dict(us_latest.release_bundle)
    microsim.policyengine_bundle.update(
        build_runtime_dataset_provenance(
            "flat_file",
            "flat_file",
            None,
            logical_name="flat_file",
        )
    )
    microsim.policyengine_bundle["flat_file"] = {"year": year, "state": fips}
    microsim.policyengine_bundle["spm"] = dict(microsim.spm_config)
    return microsim
