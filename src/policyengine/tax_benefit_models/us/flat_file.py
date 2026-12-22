"""Validate person-level flat files and run them through the bundled US model."""

import inspect
import logging
from collections.abc import Iterable
from enum import Enum
from functools import cache
from numbers import Number
from types import CodeType, FunctionType, MappingProxyType
from typing import NamedTuple, Optional, Union

import numpy as np
import pandas as pd
from policyengine_core import periods

from policyengine.countries.us.data import US_STATE_FIPS
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)

from ._state_classification import (
    STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES,
    STATE_ASSIGNMENT_OVERRIDES,
    STATE_ASSIGNMENT_REPORTED_BENEFITS,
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
# Entity IDs exposed by model variables outside the membership columns: links
# to other entities (a parent's person_id, the tax unit that claims a person, a
# Social Security worker's person_id held as text) and record IDs.
ENTITY_ID_REFERENCES = frozenset(
    {
        "ct_ui_in_loco_parentis_claimant_id",
        "medicaid_claiming_tax_unit_id",
        "parent_1_id",
        "parent_2_id",
        "social_security_dependents_worker_id",
        "social_security_disability_worker_id",
        "social_security_retirement_worker_id",
        "social_security_survivors_worker_id",
        "ss_calculator_worker_id",
        "tax_unit_household_id",
        "taxsim_taxsimid",
    }
)
SOURCE_ROLE_INPUTS = frozenset(
    {"is_household_head", "is_household_spouse", "is_spm_independent_minor_role"}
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
    "pa_philadelphia_wage_tax_resident",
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
# These geography and program lookups always use the active model's rules,
# including when households run in their recorded states.
DERIVED_FROM_STATE = frozenset(
    {
        "chip_federal_share",
        "employer_federal_unemployment_tax_rate",
        "first_county_in_state",
        "is_snap_abawd_hr1_in_effect",
        "is_snap_abawd_in_good_faith_exemption_window",
        "medicaid_ssi_recipient_state_classification",
        "per_capita_chip",
        "per_capita_chip_gross",
        "school_meal_paid_daily_subsidy",
        "slcsp_age_curve_applies",
        "slcsp_family_tier_applies",
        "snap_region",
        "snap_region_str",
        "snap_state_using_standard_utility_allowance",
        "spm_unit_state_fips",
        "state_group",
        "state_group_str",
        "state_has_universal_free_school_meals",
        "tax_unit_state",
        "taxsim_state",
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
    "three_digit_zip_code": 3,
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
    "vtd",
    "zcta",
)
STATE_ASSIGNMENT_INPUTS = ID_VARIABLES | {"state_fips"}
ETERNITY = "ETERNITY"
ANNUAL_INPUTS = {"age", *LOCATION_LABELS, *RECORDED_LOCATIONS}
POSTAL_BY_FIPS = {fips: postal for postal, fips in US_STATE_FIPS.items()}
LISTED_COLUMNS = 10
PRE_RESPONSE_INPUTS = {
    "employment_income": "employment_income_before_lsr",
    "self_employment_income": "self_employment_income_before_lsr",
    "sstb_self_employment_income": "sstb_self_employment_income_before_lsr",
    "weekly_hours_worked": "weekly_hours_worked_before_lsr",
    "long_term_capital_gains": "long_term_capital_gains_before_response",
}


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
    seen = {}
    positions = []
    headers = []
    for position, column in enumerate(people.columns):
        name, separator, suffix = column.partition("__")
        if column == "role":
            key = ("role", None)
            header = column
        else:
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
            if name in group_roles:
                first = seen[key]
                first_values = people.iloc[:, first]
                values = people.iloc[:, position]
                # Core interprets integer arrays as indices and other arrays
                # as role names. Agreement must preserve that interpretation.
                first_indices = np.asarray(first_values.values).dtype.kind in "iu"
                indices = np.asarray(values.values).dtype.kind in "iu"
                if indices == first_indices and values.astype(object).equals(
                    first_values.astype(object)
                ):
                    continue
                raise ValueError(
                    f"{column} and {people.columns[first]} disagree. "
                    f"{name} must stay the same across periods."
                )
            raise ValueError(
                f"The file gives {header} more than once. Keep one column "
                "for each variable and period."
            )
        seen[key] = position
        positions.append(position)
        headers.append(header)
    return people.iloc[:, positions].set_axis(headers, axis="columns")


def _require_replayable_periods(columns: Iterable[str], variables) -> None:
    """Reject retained inputs whose periods cannot be used and replayed."""
    for column in columns:
        name, separator, suffix = column.partition("__")
        variable = variables.get(name)
        if not separator or variable is None or name in ID_VARIABLES:
            continue
        period = periods.period(suffix)
        # Core stores a twelve-month period under a year key. Its export
        # skips keys whose units differ from the variable's definition period.
        stored_unit = period.unit
        if stored_unit == periods.MONTH and period.size == 12:
            stored_unit = periods.YEAR
        if variable.definition_period == periods.MONTH and (
            period.unit != periods.MONTH or period.size != 1
        ):
            raise ValueError(
                f"{column} needs one column per month (e.g. {name}__2024-01)."
            )
        if stored_unit != variable.definition_period:
            raise ValueError(
                f"{column} needs a {variable.definition_period} period for replay."
            )
        if variable.definition_period == periods.YEAR and period != period.this_year:
            raise ValueError(f"{column} needs a calendar-year period.")


def _group_role_names(system) -> set[str]:
    return {
        f"{system.person_entity.key}_{entity.key}_role"
        for entity in system.group_entities
    }


def _require_recognized_roles(frame: pd.DataFrame, system) -> None:
    """Validate each effective role column using the loader's precedence."""
    for entity in system.group_entities:
        column = f"{system.person_entity.key}_{entity.key}_role__{ETERNITY}"
        if column not in frame:
            column = "role"
        if column not in frame:
            continue

        values = np.asarray(frame[column].values)
        roles = entity.flattened_roles
        keys = {role.key for role in roles}
        if values.dtype.kind in "iu":
            # Core indexes the flattened roles with a native integer array.
            valid = ((values >= -len(roles)) & (values < len(roles))).all()
        else:
            valid = all(isinstance(value, str) and value in keys for value in values)
        if not valid:
            raise ValueError(
                f"{column} has an unrecognized {entity.key} role. "
                f"Use a role key ({', '.join(sorted(keys))}) or a valid integer index."
            )


def _with_pre_response_inputs(frame: pd.DataFrame, variables) -> pd.DataFrame:
    """Normalize US constructor migrations before the simulation is built."""
    renamed = {}
    duplicates = []
    source_columns = [
        column for column in frame if _variable_of(column) in PRE_RESPONSE_INPUTS
    ]
    if not source_columns:
        return frame
    _require_replayable_periods(source_columns, variables)
    for source in source_columns:
        name, _, period = source.partition("__")
        canonical_name = PRE_RESPONSE_INPUTS[name]
        if canonical_name not in variables:
            raise ValueError(f"{source} requires {canonical_name} in the US registry.")
        canonical = f"{canonical_name}__{period}"
        if canonical not in frame:
            renamed[source] = canonical
        elif frame[source].astype(object).equals(frame[canonical].astype(object)):
            duplicates.append(source)
        else:
            raise ValueError(f"{source} and {canonical} disagree. Supply one input.")
    return frame.drop(columns=duplicates).rename(columns=renamed)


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


def _id_values(
    values: pd.Series, column: str, model_dtype, *, nonnegative: bool = False
) -> pd.Series:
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
        if nonnegative and integer < 0:
            raise ValueError(f"{column} needs nonnegative ID references.")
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
        aliases = (
            _read_ids(frame, alias, year, variables[alias].dtype)
            if alias in variables
            else None
        )
        if ids is None and aliases is None:
            raise ValueError(f"The file has no {name}. Give every person a {name}.")
        if ids is None:
            ids = _id_values(aliases, _id_columns(frame, alias, year)[0], dtype)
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
        if frame[column].groupby(ids, sort=False).nunique(dropna=False).gt(1).any():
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
        return array
    if array.dtype.kind == "O" and any(
        isinstance(value, (int, np.integer)) for value in array
    ):
        raise ValueError(
            f"{column} has enum indices in an object column. Use member names or an integer column."
        )
    names = {member.name for member in enum}
    for value in array:
        if not isinstance(value, str) or value not in names:
            raise ValueError(
                f"{column} holds an invalid {enum.__name__} name {value!r}."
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
        name = _variable_of(column)
        variable = variables.get(name)
        if variable is None:
            continue
        if name in ENTITY_ID_REFERENCES and variable.value_type is str:
            updates[column] = values.astype(object).map(_text_id).astype(object)
        elif name in ENTITY_ID_REFERENCES:
            updates[column] = _id_values(
                values,
                column,
                variable.dtype,
                nonnegative=name == "medicaid_claiming_tax_unit_id",
            )
        elif variable.value_type is bool:
            updates[column] = _parsed_booleans(values, column)
        elif getattr(variable, "possible_values", None) is not None:
            updates[column] = _plain_enum_values(
                values, column, variable.possible_values
            )
        elif name == "county_fips":
            updates[column] = values.astype(object).map(_county_text).astype(object)
        elif name in LOCATION_CODES:
            length = LOCATION_CODES[name]
            codes = values.astype(object).map(
                lambda value: _code_text(value, name, length)
            )
            if name == "congressional_district_geoid":
                updates[column] = codes.replace("", "0").astype(int)
            else:
                updates[column] = codes.astype(object)
        elif variable.value_type is str:
            updates[column] = values.astype(object).map(_input_text).astype(object)
    return frame.assign(**updates)


def _input_text(value) -> str:
    """Use the same text for group comparison and model storage."""
    if pd.isna(value):
        return ""
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _text_id(value) -> str:
    """Write a text ID the way the model writes a person_id it compares with.

    A blank is no link. A CSV reader turns a column of whole-number IDs with
    blanks into floats, so ``501.0`` becomes ``"501"``, not ``"501.0"``.
    """
    if isinstance(value, (float, np.floating)) and float(value).is_integer():
        value = int(value)
    return _input_text(value).strip()


def _code_text(value, name: str, length: int) -> str:
    """Restore leading zeros when a CSV reader interpreted a code as a number."""
    if isinstance(value, (float, np.floating)) and float(value).is_integer():
        value = int(value)
    text = _input_text(value).strip()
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


def _code_names(code: CodeType) -> Iterable[str]:
    yield from code.co_names
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _code_names(constant)


class _LocalEnumSignature(NamedTuple):
    source: str
    name: str
    members: tuple[tuple[str, str, object, object], ...]
    behaviour: tuple


# Core's encoder and lookup, and the hooks that create, initialise, compare
# and find members. Core recreates a variable file's local enum in each
# registry, but every copy shares these objects with the bundled class.
_ENUM_BEHAVIOUR = (
    "encode",
    "_get_sorted_lookup_arrays",
    "__new__",
    "_new_member_",
    "__init__",
    "__eq__",
    "__hash__",
    "_missing_",
)


def _enum_behaviour(enum) -> tuple:
    # Keep each raw descriptor: a wrapper can expose the bundled function as
    # its __func__ while binding a different one.
    return (
        type(enum),
        enum.__bases__,
        tuple(
            (name, inspect.getattr_static(enum, name, None)) for name in _ENUM_BEHAVIOUR
        ),
    )


class _FormulaSignature(NamedTuple):
    code: CodeType
    closure: object
    defaults: object
    kwdefaults: object
    builtins: object
    bindings: tuple[tuple[str, object], ...]


class _OverrideSignature(NamedTuple):
    definition: tuple
    formulas: tuple[tuple[object, _FormulaSignature], ...]
    uprating_history: object
    imported_enum: object


def _local_enum_signature(formula, enum) -> Optional[_LocalEnumSignature]:
    if not isinstance(enum, type) or not issubclass(enum, Enum):
        return None
    # A clone still uses its original formula globals even if a later system
    # has reused the generated module name in sys.modules.
    module_globals = formula.__globals__
    source = formula.__code__.co_filename
    # The declaring class still owns its enum when a formula global is rebound.
    declaring_name = formula.__code__.co_qualname.partition(".")[0]
    declaring_class = module_globals.get(declaring_name)
    if (
        module_globals.get("__name__") != enum.__module__
        or module_globals.get("__file__") != source
        or getattr(declaring_class, "possible_values", None) is not enum
    ):
        return None
    return _LocalEnumSignature(
        source,
        enum.__qualname__,
        tuple(
            # Decoding and parameter lookups read the member's own name.
            (name, member.name, member.value, getattr(member, "index", None))
            for name, member in enum.__members__.items()
        ),
        # A replacement can match the source, name and members, and even be
        # installed on the declaring class, while encoding values its own way.
        _enum_behaviour(enum),
    )


def _formula_signature(formula, possible_values) -> _FormulaSignature:
    local_enum = _local_enum_signature(formula, possible_values)
    bindings = []
    for name in dict.fromkeys(_code_names(formula.__code__)):
        binding = formula.__globals__.get(name)
        if local_enum is not None and binding is possible_values:
            binding = local_enum
        bindings.append((name, binding))
    return _FormulaSignature(
        formula.__code__,
        formula.__closure__,
        formula.__defaults__,
        formula.__kwdefaults__,
        formula.__builtins__,
        tuple(bindings),
    )


def _same_bundled_formula(formula, bundled: _FormulaSignature, possible_values) -> bool:
    # Core shares compiled code across registries. It executes each variable
    # file in a separate module, recreating its local enum classes.
    if not (
        isinstance(formula, FunctionType)
        and formula.__code__ is bundled.code
        and formula.__closure__ is bundled.closure
        and formula.__defaults__ is bundled.defaults
        and formula.__kwdefaults__ is bundled.kwdefaults
        and formula.__builtins__ is bundled.builtins
    ):
        return False
    for name, expected in bundled.bindings:
        actual = formula.__globals__.get(name)
        if isinstance(expected, _LocalEnumSignature):
            if actual is not possible_values or (
                _local_enum_signature(formula, actual) != expected
            ):
                return False
        elif actual is not expected:
            return False
    return True


def _enum_definition(enum) -> object:
    # The enum the variable stores, by what encoding, decoding and lookups
    # read, whether its file declares it or imports it. Formula globals
    # don't show an imported enum replaced on the variable alone.
    if not (isinstance(enum, type) and issubclass(enum, Enum)):
        return enum
    return (
        enum.__qualname__,
        tuple(
            (key, member.name, member.value, getattr(member, "index", None))
            for key, member in enum.__members__.items()
        ),
        _enum_behaviour(enum),
    )


def _imported_enum(variable) -> object:
    # An enum the variable's file imports is one class for the whole process,
    # so a caller's copy must be that class: its members are what the formula
    # compares against. Core recreates an enum the file declares itself in
    # each registry, so those match on their definition instead.
    enum = getattr(variable, "possible_values", None)
    if not (isinstance(enum, type) and issubclass(enum, Enum)):
        return None
    return None if enum.__module__ == type(variable).__module__ else enum


def _default_definition(variable) -> object:
    default = variable.default_value
    if isinstance(default, Enum):
        return (default.name, default.value, default.index)
    if variable.value_type in (bool, int, float):
        # Core fills a missing input with this value in the variable's dtype,
        # where numbers that compare equal can differ (0 and -0.0).
        try:
            return np.asarray(default, dtype=variable.dtype).tobytes()
        except (TypeError, ValueError, OverflowError):
            return default
    return default


def _override_definition(variable) -> tuple:
    # Copy the declarative terms out of the registry so later mutations of
    # a variable or its lists cannot change the trusted definition.
    adds, subtracts, parameter_dependencies = (
        (type(terms), tuple(terms) if isinstance(terms, list) else terms)
        for terms in (
            variable.adds,
            variable.subtracts,
            variable.exhaustive_parameter_dependencies,
        )
    )
    entity = variable.entity
    return (
        adds,
        subtracts,
        variable.defined_for,
        variable.end,
        variable.definition_period,
        # Loading groups a flat file's rows by the entity's plural.
        (entity.key, entity.plural, entity.is_person),
        variable.value_type,
        variable.dtype,
        _default_definition(variable),
        _enum_definition(getattr(variable, "possible_values", None)),
        variable.quantity_type,
        variable.is_period_size_independent,
        variable.uprating,
        variable.requires_computation_after,
        variable.set_input,
        variable.calculate_output,
        parameter_dependencies,
        variable.min_value,
        variable.max_value,
    )


def _uprating_history(variable, parameters) -> Optional[tuple]:
    if variable.uprating is None:
        return None
    try:
        parameter = parameters.get_child(variable.uprating)
    except (AttributeError, ValueError):
        return ()
    return tuple(
        (entry.instant_str, entry.value)
        for entry in getattr(parameter, "values_list", ())
    )


@cache
def _bundled_override_signatures():
    from policyengine_us.system import CountryTaxBenefitSystem

    # Build independently of the exported US registry, which callers can
    # modify before preparation or even before the first flat-file call.
    system = CountryTaxBenefitSystem()
    names = set().union(
        *(_override_dependency_closure(name) for name in STATE_ASSIGNMENT_OVERRIDES)
    )
    variables = system.variables
    return MappingProxyType(
        {
            name: _OverrideSignature(
                _override_definition(variable),
                tuple(
                    (
                        date,
                        _formula_signature(
                            formula, getattr(variable, "possible_values", None)
                        ),
                    )
                    for date, formula in variable.formulas.items()
                ),
                _uprating_history(variable, system.parameters),
                _imported_enum(variable),
            )
            for name in names
            if (variable := variables.get(name)) is not None
        }
    )


def _can_keep_in_assigned_state(name: str, variables) -> bool:
    variable = variables.get(name)
    if variable is None:
        return False
    if variable.is_input_variable():
        return True
    if name in STATE_ASSIGNMENT_REPORTED_BENEFITS:
        reported = variables.get(STATE_ASSIGNMENT_REPORTED_BENEFITS[name])
        return reported is not None and reported.is_input_variable()
    return name in STATE_ASSIGNMENT_OVERRIDES and _matches_bundled_override(
        name, variables
    )


def _routes_reported_benefits(system) -> bool:
    # Without this compatibility, a supplied benefit overrides its formula.
    return bool(getattr(system, "_social_security_input_compatibility", False))


def _matches_bundled_override(name: str, variables) -> bool:
    variable = variables.get(name)
    if variable is None:
        return False
    bundled = _bundled_override_signatures().get(name)
    if bundled is None:
        return False
    return (
        _override_definition(variable) == bundled.definition
        and (
            bundled.imported_enum is None
            or getattr(variable, "possible_values", None) is bundled.imported_enum
        )
        and len(variable.formulas) == len(bundled.formulas)
        and all(
            _same_bundled_formula(
                variable.formulas.get(date),
                formula,
                getattr(variable, "possible_values", None),
            )
            for date, formula in bundled.formulas
        )
        and all(
            _matches_bundled_override(dependency, variables)
            for dependency in STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES.get(name, ())
        )
    )


def _override_dependency_closure(name: str) -> set[str]:
    """Include the retained variable itself and every audited dependency."""
    pending = [name]
    dependencies = set()
    while pending:
        dependency = pending.pop()
        if dependency not in dependencies:
            dependencies.add(dependency)
            pending.extend(STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES.get(dependency, ()))
    return dependencies


def _disabled_reasons(name: str, system) -> list[str]:
    variable = system.variables.get(name)
    if variable is None:
        return []
    # Core checks both flags before reading a supplied value. The caller can
    # calculate beyond the input years, so inspect the whole abolition history.
    abolitions = getattr(getattr(system.parameters, "gov", None), "abolitions", None)
    parameter = getattr(abolitions, name, None)
    reasons = []
    if variable.is_neutralized:
        reasons.append("neutralized")
    if any(entry.value for entry in getattr(parameter, "values_list", ())):
        reasons.append("abolished")
    return reasons


def _refuse_disabled_structure(prepared_names: set[str], system, arm: str) -> None:
    # The model resolves state_fips through the state labels. Protect the
    # geography and IDs written by preparation plus supplied structural
    # references and roles. Core reads raw role fields directly when building
    # populations, so only registered variables have a policy flag to check.
    supplied_structure = prepared_names.intersection(
        set(RECORDED_LOCATIONS)
        | ENTITY_ID_REFERENCES
        | SOURCE_ROLE_INPUTS
        | _group_role_names(system)
        | {"role", *PRE_RESPONSE_INPUTS.values()}
    )
    names = STATE_ASSIGNMENT_INPUTS.union(STATE_LABELS, supplied_structure)
    disabled = [
        f"{name} is {reason}"
        for name in sorted(names)
        for reason in _disabled_reasons(name, system)
    ]
    if disabled:
        raise ValueError(
            "Flat-file simulation requires enabled geography and structural inputs "
            f"under the {arm} policy: {', '.join(disabled)}."
        )


def _refuse_changed_override_policy(names: set[str], system, arm: str) -> None:
    # A supplied aggregate never reads policy defaults from disabled components.
    changed = []
    for name in sorted(names.intersection(STATE_ASSIGNMENT_OVERRIDES)):
        if system.variables[name].is_input_variable():
            continue
        if not system.auto_carry_over_input_variables:
            changed.append(f"{name} (input carry-over is disabled)")
        for dependency in sorted(_override_dependency_closure(name)):
            variable = system.variables[dependency]
            changed.extend(
                f"{name} ({dependency} is {reason})"
                for reason in _disabled_reasons(dependency, system)
            )
            # Inputs may also read a policy index when Core carries them to a
            # later period, even though the variable has no formula.
            if (
                _uprating_history(variable, system.parameters)
                != _bundled_override_signatures()[dependency].uprating_history
            ):
                changed.append(f"{name} ({dependency} has changed uprating)")
    if changed:
        raise ValueError(
            f"State assignment cannot keep retained overrides under the {arm} "
            f"policy: {', '.join(changed)}. Remove the supplied overrides "
            "or run in recorded states."
        )


def _state_derived_columns(frame: pd.DataFrame, variables, assigned: bool) -> list[str]:
    from policyengine_us.model_api import STATES

    derived = DERIVED_FROM_STATE.union(STATES)
    if assigned:
        derived = derived.union(STATE_LABELS, LOCAL_GEOGRAPHY)
        supplied = {_variable_of(column) for column in frame}.intersection(variables)
        derived |= {
            name
            for name in supplied - derived
            if not _can_keep_in_assigned_state(name, variables)
        }
    return [column for column in frame if _variable_of(column) in derived]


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
        stored = _value_at(frame, name, year)
        if stored is None:
            stored = frame[min(columns, key=_year_of)]
        for column in columns:
            if column == stored.name:
                continue
            if not frame[column].equals(stored):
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
    and permanent model inputs use `ETERNITY`. Use one calendar year per
    annual input column and one month per monthly input column. Identical
    dated role columns are combined and unrecognized roles are refused.
    Membership aliases are validated in their own model dtype and recoded
    to group positions. Ages must be finite in model storage. ID references
    must fit their model storage type exactly. A Medicaid claimant ID of
    zero means no known claimant. Earnings, weekly hours and long-term
    capital gains are normalized to their pre-response inputs. Values
    supplied under both names for the same period must agree.

    With recorded geography, give each household a fixed `state_fips` and
    optionally `county_fips` and other location codes. Pass a postal or FIPS
    code as `state` to assign every household to that state and clear their
    recorded locations. Both modes clear stored state flags and designated
    state lookups. State assignment also clears residence inputs and
    formula overrides outside the audited set. It retains audited provider
    areas, source IDs and roles, and observations whose bundled definitions
    pass through or sum/subtract fixed terms with only pure input leaves
    and no cleared geography, state flags or policy parameters. Calculated
    outcomes such as `eitc` are dropped. Supplied person and group weights
    are retained, along with pure inputs outside the geography and state
    rules. This function prepares inputs. `flat_file_microsimulation` checks
    the effective policies when it uses them.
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
    group_roles = _group_role_names(system)
    frame = _without_unknown_columns(people, variables, group_roles)
    frame = _with_periods(frame, year, variables, group_roles)
    frame = _with_pre_response_inputs(frame, variables)
    _require_recognized_roles(frame, system)
    years = _input_years(frame, year)
    if fips is not None:
        unsafe_structure = sorted(
            name
            for name in STATE_ASSIGNMENT_INPUTS
            if not _can_keep_in_assigned_state(name, variables)
        )
        if unsafe_structure:
            raise ValueError(
                "State assignment requires audited structural inputs. "
                f"Remove the formula changes for {', '.join(unsafe_structure)}."
            )
        frame = frame.assign(**{f"state_fips__{y}": fips for y in sorted(years)})
    dropped = _state_derived_columns(frame, variables, assigned=fips is not None)
    if dropped:
        logging.warning(
            "The run ignores supplied state-derived or unaudited formula inputs: %s.",
            ", ".join(sorted({_variable_of(column) for column in dropped})),
        )
        frame = frame.drop(columns=dropped)
    _require_replayable_periods(frame, variables)
    frame = _with_plain_inputs(frame, variables)
    if _value_at(frame, "age", year) is None:
        raise ValueError(
            f"The file has no age for {year}, so everyone would run as a 40-year-old."
        )
    for column in _columns_of(frame, "age"):
        ages = pd.to_numeric(frame[column], errors="coerce")
        if np.isrealobj(ages) and np.isfinite(ages).fillna(False).all():
            with np.errstate(over="ignore", invalid="ignore"):
                if np.isfinite(ages.to_numpy(dtype=variables["age"].dtype)).all():
                    continue
        raise ValueError(
            f"{column} needs a finite age in model storage for every person."
        )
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
    before calling this helper. Extra arguments go to the US Microsimulation
    constructor. A supplied `reform` is applied once, and `sim.baseline`
    retains the starting system's policy, the same normalized inputs and
    the same resolved SPM selection. After structural reforms, both the run
    and baseline policies must leave required geography and structural inputs
    enabled in recorded and assigned states. That includes the pre-response
    inputs preparation writes and the model's state resolution variables.
    Neutralization or abolition at any instant causes construction to fail.
    State assignment checks audited overrides against independent bundled
    definitions. It refuses a retained formula-backed override if either
    policy changes its definition or an audited dependency's definition,
    neutralizes or abolishes either at any instant, changes their uprating,
    or disables input carry-over. These checks apply at construction.

    After state assignment, pass `spm={"geography_kind": "national"}` to
    calculate national SPM thresholds. The simulation's `policyengine_bundle`
    records the input year, assigned state and resolved SPM selection.
    """
    from policyengine_core.data import Dataset
    from policyengine_us import Microsimulation
    from policyengine_us.spm import clone_spm_system
    from policyengine_us.system import system

    if "dataset" in kwargs:
        raise ValueError("flat_file_microsimulation builds its dataset from `people`.")

    class FlatFileMicrosimulation(Microsimulation):
        def __init__(self, *, reform=None, tax_benefit_system=None, **kwargs):
            if reform is not None:
                if tax_benefit_system is not None:
                    self.default_tax_benefit_system_instance = clone_spm_system(
                        tax_benefit_system, copy_receipts=False
                    )
                # The country constructor clones the explicit starting system
                # and configures both arms' SPM providers. Core applies the
                # reform to the clone and binds the baseline to the instance default.
                tax_benefit_system = self.default_tax_benefit_system_instance
            super().__init__(
                reform=reform, tax_benefit_system=tax_benefit_system, **kwargs
            )

        def build_from_populations(self, populations):
            super().build_from_populations(populations)
            # The county formula otherwise reuses the most recent cached county.
            self.get_holder("county")._do_not_store = True

    starting_system = kwargs.get("tax_benefit_system")
    if starting_system is None:
        starting_system = system
    fips = None if state is None else _state_fips(state)
    prepared = _prepare_flat_file(people, year, fips, starting_system)
    prepared_names = {_variable_of(column) for column in prepared}
    names = prepared_names.intersection(starting_system.variables)
    # The model stores a reported benefit as its own input, not an override.
    retained_overrides = {
        name
        for name in names
        if not starting_system.variables[name].is_input_variable()
        and name not in STATE_ASSIGNMENT_REPORTED_BENEFITS
    }
    microsim = FlatFileMicrosimulation(
        dataset=Dataset.from_dataframe(prepared, year),
        spm=resolve_spm_selection(spm),
        **kwargs,
    )
    # The US constructor appends pre-response names that Core may already
    # have recorded while loading the flat file.
    microsim.input_variables = list(dict.fromkeys(microsim.input_variables))
    # The constructor has applied both user and parameter-triggered reforms.
    arms = [("run's", microsim.tax_benefit_system)]
    if microsim.baseline is not None:
        arms.append(("baseline", microsim.baseline.tax_benefit_system))
    for arm, effective_system in arms:
        _refuse_disabled_structure(prepared_names, effective_system, arm)
        if fips is not None:
            effective_variables = effective_system.variables
            unsafe = sorted(
                name
                for name in names
                if not _can_keep_in_assigned_state(name, effective_variables)
                or (
                    name in retained_overrides
                    and not _matches_bundled_override(name, effective_variables)
                )
                or (
                    name in STATE_ASSIGNMENT_REPORTED_BENEFITS
                    and not _routes_reported_benefits(effective_system)
                )
            )
            if unsafe:
                raise ValueError(
                    "State assignment cannot keep inputs with unaudited formulas "
                    f"under the {arm} policy: {', '.join(unsafe)}. Remove the "
                    "supplied overrides or run in recorded states."
                )
            _refuse_changed_override_policy(names, effective_system, arm)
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
