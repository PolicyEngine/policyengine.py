"""Run a researcher's own flat file through the bundled US model.

A flat file holds one row per person, as a survey extract does. A simulated
instrument runs the same people through each state's rules, so moving the file
to a state has to carry everything that depends on the state: a stored county or
state label from the old state would otherwise contradict the new ``state_fips``.

``prepare_flat_file`` does that work and checks the file first, because a missing
column does not fail on its own: without ``state_fips`` every household runs as
California. It adds periods to variable columns, preserves the bare ``role``
column, and puts each person's groups on their own row.
"""

import hashlib
import logging
import sys
from enum import Enum
from numbers import Number
from pathlib import Path
from typing import Optional, Union

import numpy as np
import pandas as pd
from policyengine_core import periods
from policyengine_core.enums import EnumArray
from policyengine_core.holders import (
    set_input_dispatch_by_period,
    set_input_divide_by_period,
)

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
        "snap_region",
        "snap_region_str",
        "spm_unit_state_fips",
        "state_group",
        "state_group_str",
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
COUNTY_NAMES = ("county", "county_str")
STATE_NAMING_GEOGRAPHY = (
    *GEOID_LENGTHS,
    *COUNTY_NAMES,
    "congressional_district_geoid",
)
ETERNITY = "ETERNITY"
ANNUAL_INPUTS = {"age", "state_fips", *STATE_LABELS, *STATE_NAMING_GEOGRAPHY}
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
    """Use the loader's period parser so aliases cannot overwrite an input."""

    def column_name(column):
        name, separator, suffix = str(column).partition("__")
        if name == "role" and not separator:
            return name
        if not separator:
            suffix = str(year)
        try:
            period = periods.period(suffix)
        except ValueError as error:
            raise ValueError(f"{column} has an invalid period.") from error
        if name in ANNUAL_INPUTS and (
            period.unit != periods.YEAR or period != period.this_year
        ):
            raise ValueError(f"{column} needs a calendar-year period.")
        if name in group_roles or variables[name].definition_period == periods.ETERNITY:
            suffix = ETERNITY
        else:
            suffix = str(period)
        return f"{name}__{suffix}"

    # The loader uses the first role column for each entity across all periods.
    names = people.columns.map(lambda column: _variable_of(str(column)))
    later_roles = names.isin(group_roles) & names.duplicated()
    frame = people.loc[:, ~later_roles].rename(columns=column_name)
    repeated = frame.columns[frame.columns.duplicated()].unique().tolist()
    if repeated:
        raise ValueError(
            f"The file gives {', '.join(repeated)} more than once. Keep one column "
            "for each variable and period."
        )
    return frame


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


def _id_values(values: pd.Series, name: str, model_dtype) -> pd.Series:
    """Keep exact whole-number IDs and number other labels in file order."""
    if values.isna().any():
        raise ValueError(f"{name} has blanks. Every row needs one.")

    dtype = np.dtype(model_dtype)
    if dtype.kind == "f":
        largest = int(np.finfo(dtype).max)
        smallest = -largest
        sequential_limit = 1 << (np.finfo(dtype).nmant + 1)
    else:
        smallest, largest = np.iinfo(dtype).min, np.iinfo(dtype).max
        sequential_limit = largest

    storage = dtype if dtype.kind == "f" else "int64"
    numeric_only = True
    has_boolean = False
    has_numeric = False
    fits = True
    invalid = f"{name} needs whole numbers for numeric IDs."
    # Factorisation and unique() equate True with 1 and False with 0.
    for value in values.array:
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"{name} has blanks. Every row needs one.")
        if isinstance(value, bool | np.bool_):
            has_boolean = True
        elif isinstance(value, Number):
            has_numeric = True
            if isinstance(value, complex | np.complexfloating):
                raise ValueError(invalid)
            try:
                integer = int(value)
            except (ValueError, OverflowError) as error:
                raise ValueError(invalid) from error
            if integer != value:
                raise ValueError(invalid)
            fits &= (
                smallest <= integer <= largest and int(dtype.type(integer)) == integer
            )
            continue
        numeric_only = False

    if has_boolean and has_numeric:
        raise ValueError(f"{name} mixes Boolean and numeric IDs. Use one ID type.")
    if numeric_only:
        if fits:
            return values.astype(storage)
        logging.warning(
            f"{name} holds values too large to store exactly, so the run numbers "
            "them in file order."
        )
    codes, labels = pd.factorize(values)
    if len(labels) - 1 > sequential_limit:
        raise ValueError(f"{name} has too many distinct IDs for the model to store.")
    return pd.Series(codes, index=values.index, dtype=storage)


def _in_file_order(ids: pd.Series) -> pd.Series:
    """Number groups in the order the file first names them.

    The loader sorts groups by membership ID. Numbering memberships this way
    makes results follow each group's first appearance in the file.
    """
    return pd.Series(pd.factorize(ids)[0], index=ids.index)


def _with_person_level_ids(frame: pd.DataFrame, year: int, variables) -> pd.DataFrame:
    """Put each person's ID and group memberships on their own row.

    ``{group}_id`` keeps the file's own numeric IDs when the model can store them.
    """
    memberships = {}
    for group in GROUP_ENTITIES:
        columns = _id_columns(frame, f"{group}_id", year) + _id_columns(
            frame, f"person_{group}_id", year
        )
        if columns:
            dtype = variables[f"{group}_id"].dtype
            ids = _id_values(frame[columns[0]], columns[0], dtype)
            membership = _in_file_order(ids)
            for column in columns[1:]:
                if not _in_file_order(_id_values(frame[column], column, dtype)).equals(
                    membership
                ):
                    raise ValueError(
                        f"{columns[0]} and {column} disagree on group membership."
                    )
            memberships[group] = (ids, membership)
    missing = [group for group in GROUP_ENTITIES if group not in memberships]
    if missing:
        names = ", ".join(f"{group}_id" for group in missing)
        raise ValueError(
            f"The file has no {names}. A flat file needs one of these on every "
            "person's row to say who belongs together."
        )

    person_columns = _id_columns(frame, "person_id", year)
    if person_columns:
        dtype = variables["person_id"].dtype
        persons = _id_values(frame[person_columns[0]], person_columns[0], dtype)
        if persons.duplicated().any():
            raise ValueError("person_id repeats. A flat file holds one row per person.")
        for column in person_columns[1:]:
            _id_values(frame[column], column, dtype)
            if not frame[column].equals(frame[person_columns[0]]):
                raise ValueError(
                    f"person_id must stay the same across periods ({column})."
                )
    else:
        persons = pd.Series(np.arange(len(frame)), index=frame.index)

    frame = frame.drop(
        columns=[
            column for column in frame.columns if _variable_of(column) in ID_VARIABLES
        ]
    )
    identifiers = {f"person_id__{year}": persons}
    for group, (ids, membership) in memberships.items():
        identifiers[f"{group}_id__{year}"] = ids
        identifiers[f"person_{group}_id__{year}"] = membership
    return frame.assign(**identifiers)


def _require_groups_within_households(frame: pd.DataFrame, year: int) -> None:
    """Refuse IDs numbered within households, which would merge strangers."""
    households = frame[f"person_household_id__{year}"]
    for group in GROUP_ENTITIES[1:]:
        ids = frame[f"person_{group}_id__{year}"]
        if households.groupby(ids).nunique().gt(1).any():
            raise ValueError(
                f"Some {group}_id values span several households. Number each "
                f"{group} across the whole file, not within its household."
            )


def _require_group_values_agree(frame: pd.DataFrame, year: int, variables) -> None:
    """Refuse a group's rows that disagree, since the first row would win."""
    by_group: dict[str, list[str]] = {}
    for column in frame.columns:
        name = _variable_of(column)
        if name in ID_VARIABLES or name not in variables:
            continue
        group = variables[name].entity.key
        if group in GROUP_ENTITIES:
            by_group.setdefault(group, []).append(column)
    for group, columns in by_group.items():
        ids = frame[f"person_{group}_id__{year}"]
        spread = frame[columns].groupby(ids, sort=False).nunique(dropna=False).max()
        disagreeing = spread[spread > 1].index.tolist()
        if disagreeing:
            listed = ", ".join(disagreeing[:LISTED_COLUMNS])
            raise ValueError(
                f"The rows of one {group} disagree on {listed}, which hold one "
                f"value per {group}. Give each person the {group}'s value."
            )


def _county_text(value) -> str:
    """A county FIPS code as five-digit text, or blank for no county.

    ``read_csv`` turns 06037 into 6037, or 6037.0 next to a blank.
    """
    if pd.isna(value):
        return ""
    if isinstance(value, bytes):
        value = value.decode()
    if isinstance(value, float | np.floating) and float(value).is_integer():
        value = int(value)
    text = str(value).strip()
    if not text:
        return ""
    if not text.isascii() or not text.isdecimal() or len(text) > COUNTY_FIPS_LENGTH:
        raise ValueError(f"county_fips holds {value!r}, which is no county FIPS code.")
    return text.zfill(COUNTY_FIPS_LENGTH)


def _with_text_counties(frame: pd.DataFrame) -> pd.DataFrame:
    counties = {
        column: frame[column].map(_county_text)
        for column in _columns_of(frame, "county_fips")
    }
    return frame.assign(**counties)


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
            "when it resolves an unmatched FIPS. A stored county can take precedence."
        )


def _enum_origin(enum: type[Enum]) -> Optional[tuple[str, Path]]:
    module = sys.modules.get(enum.__module__)
    source = getattr(module, "__file__", None)
    if source is None:
        return None
    return enum.__qualname__, Path(source).resolve()


def _with_enum_names(frame: pd.DataFrame, variables) -> pd.DataFrame:
    """Use the loader's enum encoding before comparing places by name."""
    from policyengine_us.variables.household.demographic.geographic.county.county_enum import (
        County,
    )
    from policyengine_us.variables.household.demographic.geographic.state_code import (
        StateCode,
    )
    from policyengine_us.variables.household.demographic.geographic.state_name import (
        StateName,
    )

    # Core loads the same variable file under a distinct module name per system.
    # Match those enum classes by source and qualified name.
    places = {"state_code": StateCode, "state_name": StateName, "county": County}
    names = {}
    for name, model_enum in places.items():
        columns = _columns_of(frame, name)
        if not columns:
            continue
        enum = variables[name].possible_values
        allowed_enums = {enum, model_enum}
        allowed_origins = {_enum_origin(cls) for cls in allowed_enums} - {None}
        members = np.array([member.name for member in enum])
        for column in columns:
            values = np.asarray(frame[column].values)
            if values.dtype.kind == "O":
                values = values.copy()
                for index, value in enumerate(values):
                    if not isinstance(value, Enum):
                        continue
                    cls = type(value)
                    if cls not in allowed_enums:
                        if _enum_origin(cls) not in allowed_origins:
                            raise ValueError(
                                f"{column} holds a member outside {enum.__name__}."
                            )
                        allowed_enums.add(cls)
                    values[index] = value.name
            if (
                values.dtype.kind in "iu"
                and ((values < 0) | (values >= len(members))).any()
            ):
                raise ValueError(f"{column} holds an invalid {enum.__name__} index.")
            try:
                indices = np.asarray(enum.encode(values))
            except (TypeError, ValueError) as error:
                raise ValueError(f"Invalid {column}: {error}") from error
            if ((indices < 0) | (indices >= len(members))).any():
                raise ValueError(f"{column} holds an invalid {enum.__name__} index.")
            names[column] = members[indices]
    return frame.assign(**names)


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
    """The state FIPS code each value names, blank where it names none."""
    if name in COUNTY_NAMES:
        # "LOS_ANGELES_COUNTY_CA" names California; "UNKNOWN" names nothing.
        return (
            values.astype(str)
            .str.strip()
            .str.upper()
            .str.extract(r"(?:_|,\s*)([A-Z]{2})$", expand=False)
            .map(US_STATE_FIPS)
        )
    if name == "congressional_district_geoid":
        states = pd.to_numeric(values, errors="coerce").floordiv(100)
    else:
        codes = values.astype(str).str.removesuffix(".0").str.zfill(GEOID_LENGTHS[name])
        states = pd.to_numeric(codes.str[:2], errors="coerce")
    return states.where(states > 0)


def _geography_read(frame: pd.DataFrame, name: str, year: int) -> Optional[pd.Series]:
    """The column of ``name`` that a run in ``year`` reads."""
    if name == "county" and f"{name}__{year}" not in frame:
        # The model reads the latest stored county, whichever year that is.
        columns = _columns_of(frame, name)
        return frame[max(columns, key=_year_of)] if columns else None
    if name == "county_str":
        # Unlike county, its formula uses the county for the requested year.
        return frame.get(f"{name}__{year}")
    return _value_at(frame, name, year)


def _require_coherent_geography(
    frame: pd.DataFrame, year: int, years: set[int], default_state: int
) -> None:
    """Check a file that keeps its own states, since nothing moves them here."""
    required_years = {year, *map(_year_of, _columns_of(frame, "age"))}
    for read_year in sorted(years):
        state = _value_at(frame, "state_fips", read_year)
        if state is None:
            if read_year in required_years:
                raise ValueError(
                    f"The file has no state_fips for {read_year}, so every household "
                    "would run as California. Add the column, or pass state= to run "
                    "them all in one state."
                )
            state = pd.Series(default_state, index=frame.index)
        for name in STATE_NAMING_GEOGRAPHY:
            stored = _geography_read(frame, name, read_year)
            if stored is None:
                continue
            named = _named_state(name, stored)
            if (named.notna() & named.ne(state)).any():
                raise ValueError(
                    f"Some rows hold a {name} outside their state_fips for "
                    f"{read_year}. Correct them, or pass state= to run the file in "
                    "one state, which clears it."
                )

        for label in STATE_LABELS:
            stored = frame.get(f"{label}__{read_year}")
            if (
                stored is not None
                and stored.astype(str).ne(state.map(POSTAL_BY_FIPS)).any()
            ):
                raise ValueError(
                    f"Some rows hold a {label} that disagrees with state_fips. "
                    "Correct them, or pass state= to run the file in one state."
                )


def _digest(frame: pd.DataFrame, simulation) -> str:
    """Fingerprint the prepared frame and the model's stored inputs."""
    digest = hashlib.sha256()

    def add_text(value: str) -> None:
        encoded = value.encode("utf-8", errors="surrogatepass")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)

    def add_values(values) -> None:
        dtype = values.dtype
        add_text(str(dtype))
        add_text(str(len(values)))
        if isinstance(dtype, np.dtype) and not dtype.hasobject:
            add_text(dtype.str)
            digest.update(np.asarray(values).tobytes())
        else:
            # NumPy reads False and "False" differently in an object column.
            for value in values:
                kind = type(value)
                add_text(f"{kind.__module__}.{kind.__qualname__}")
                add_text(repr(value))

    def add_enum(values: EnumArray, variable) -> None:
        enum = values.possible_values
        module = enum.__module__
        # Core gives loaded variable modules process-specific names. For an
        # enum defined alongside its variable, use the stable source path.
        if module == type(variable).__module__ and variable.module_name:
            module = variable.module_name
        add_text(module)
        add_text(enum.__qualname__)
        names = {member.index: member.name for member in enum}
        # The stored integer array already gives the order and multiplicity.
        selected = np.unique(np.asarray(values))
        add_text(str(len(selected)))
        for index in selected:
            add_text(names.get(index, ""))

    add_text(str(len(frame.columns)))
    for column in sorted(frame.columns):
        add_text(column)
        add_values(frame[column].array)

    # The core can allocate overlapping input periods in column order.
    # Include its stored inputs so either allocation has its own fingerprint.
    for name, branch, period in sorted(simulation._user_input_keys):
        holder = simulation.get_holder(name)
        values = holder.get_array(period, branch)
        if values is not None:
            add_text(name)
            add_text(branch)
            add_text(str(period))
            if isinstance(values, EnumArray) and values.possible_values is not None:
                add_text("enum")
                add_enum(values, holder.variable)
            else:
                add_text("array")
            add_values(values)
    return digest.hexdigest()


def prepare_flat_file(
    people: pd.DataFrame,
    *,
    year: int,
    state: Optional[Union[str, int]] = None,
) -> pd.DataFrame:
    """Check a flat file and write it in the form the model loader reads.

    Args:
        people: One row per person, with a group ID for each of the household,
            tax unit, SPM unit, family and marital unit, plus ``age``. Columns
            are named ``variable`` or ``variable__period``. ``person_id`` is
            optional. Preparation keeps the role columns the loader reads and
            logs unused columns against the base US registry. It clears stored
            copies of state-derived fields such as ``state_group``.
        year: The year the file describes. A column without a period holds that
            year's value.
        state: A postal code or FIPS code to run every household in. It applies
            to every year the file holds and clears stored state labels and
            household geography such as county, ZIP and tract. Supplied child-care
            provider rate areas are preserved. Leave it unset to keep the file's
            own ``state_fips``, which then has to agree with those columns.

    Returns:
        A new frame, leaving ``people`` as it was. Results come back with
        groups in the order the file first names them. The frame holds no
        county inputs for years without a supplied county, so a simulation
        that loads it directly can carry a county it infers for one year into
        another. Pass the original frame to ``flat_file_microsimulation`` for
        results.
    """
    from policyengine_us.system import system

    return _prepare_flat_file(people, year, state, system)


def _prepare_flat_file(people: pd.DataFrame, year: int, state, system) -> pd.DataFrame:
    variables = system.variables
    group_roles = {
        f"{system.person_entity.key}_{entity.key}_role"
        for entity in system.group_entities
    }
    if people.empty:
        raise ValueError("The file has no rows.")
    frame = _without_unknown_columns(people, variables, group_roles)
    frame = _with_periods(frame, year, variables, group_roles)
    years = _input_years(frame, year)
    if state is not None:
        frame = _in_state(frame, _state_fips(state), years)
    frame = frame.drop(
        columns=[
            column
            for column in frame.columns
            if _variable_of(column) in DERIVED_FROM_STATE
        ]
    )
    if _value_at(frame, "age", year) is None:
        raise ValueError(
            f"The file has no age for {year}, so everyone would run as a 40-year-old."
        )
    for column in _columns_of(frame, "age"):
        ages = pd.to_numeric(frame[column], errors="coerce")
        if not np.isfinite(ages).fillna(False).all():
            raise ValueError(f"{column} needs a finite age for every person.")
    frame = _with_person_level_ids(frame, year, variables)
    _require_groups_within_households(frame, year)
    if state is None:
        for column in _columns_of(frame, "state_fips"):
            try:
                frame[column] = frame[column].map(_state_fips)
            except (TypeError, ValueError) as error:
                raise ValueError(f"Invalid state_fips in {column}: {error}") from error
        frame = _with_text_counties(frame)
        frame = _with_enum_names(frame, variables)
        default_state = variables["state_fips"].default_value
        _require_coherent_geography(frame, year, years, default_state)
        _warn_unknown_county_fips(frame)
    _require_group_values_agree(frame, year, variables)
    # Core loads in frame order. Input handlers can read these fields as they
    # run, so load the prepared geography before the other model inputs.
    geography = [
        column
        for name in ("state_fips", "county_fips", *COUNTY_NAMES)
        for column in _columns_of(frame, name)
    ]
    geography_columns = set(geography)
    columns = geography + [
        column for column in frame if column not in geography_columns
    ]
    return frame.loc[:, columns]


def _has_custom_input_handler(variable) -> bool:
    handler = getattr(variable, "set_input", None)
    return bool(handler) and handler not in (
        set_input_dispatch_by_period,
        set_input_divide_by_period,
    )


def _with_custom_inputs_last(frame: pd.DataFrame, variables, year: int) -> pd.DataFrame:
    """Load ordinary inputs before variables whose custom handler will run."""
    custom_variables = set()
    for column in frame:
        name, _, suffix = column.partition("__")
        variable = variables.get(name)
        if (
            _has_custom_input_handler(variable)
            and periods.period(suffix or year).unit != variable.definition_period
        ):
            custom_variables.add(name)
    if not custom_variables:
        return frame
    # Keep all periods of a variable in order so overlapping inputs are
    # allocated as Core would allocate them in the original column order.
    columns = sorted(
        frame.columns, key=lambda column: _variable_of(column) in custom_variables
    )
    return frame.loc[:, columns]


def flat_file_microsimulation(
    people: pd.DataFrame,
    *,
    year: int,
    state: Optional[Union[str, int]] = None,
    spm: Optional[Union[SPMSelection, dict[str, object]]] = None,
    **kwargs,
):
    """Build a bundled ``Microsimulation`` over a researcher's own flat file.

    A file moved to a ``state`` loads without county inputs. The county enum
    formula uses the state's first county by default. Pass
    ``spm={"geography_kind": "national"}`` for national SPM thresholds.

    Pass the original frame for inputs added by ``reform=`` on the default
    system. With an explicit tax-benefit system, register those inputs on that
    system before calling this helper. Variables with custom period-conversion
    handlers load after ordinary inputs, in file order.

    Args:
        people: The flat file, as ``prepare_flat_file`` describes.
        year: The year the file describes.
        state: The state to run every household in, or ``None`` for the file's
            own ``state_fips``.
        spm: The SPM selection, which defaults to the bundle's.
        **kwargs: Passed on to ``Microsimulation``, for example ``reform``.

    Returns:
        A ``Microsimulation`` carrying this release's ``policyengine_bundle``,
        whose ``flat_file`` entry records the year, the state and a SHA-256
        fingerprint of the prepared frame and the model's stored inputs.
    """
    from policyengine_core.data import Dataset
    from policyengine_us import Microsimulation

    if "dataset" in kwargs:
        raise ValueError("flat_file_microsimulation builds its dataset from `people`.")

    class FlatFileMicrosimulation(Microsimulation):
        def build_from_populations(self, populations):
            super().build_from_populations(populations)
            # The county formula reuses stored counties across years. Set this
            # before Core loads inputs, since an input handler can run formulas.
            self.get_holder("county")._do_not_store = True

        def build_from_dataset(self):
            # The default US system registers reform variables before loading.
            prepared = _prepare_flat_file(
                self.dataset.load(), year, state, self.tax_benefit_system
            )
            prepared = _with_custom_inputs_last(
                prepared, self.tax_benefit_system.variables, year
            )
            self.dataset = Dataset.from_dataframe(prepared, year)
            self.default_calculation_period = self.dataset.time_period
            # Core's subsample rebuild needs the preexisting baseline's policy.
            baseline = self.baseline
            registered_baseline = (
                baseline is not None and self.branches.get("baseline") is baseline
            )
            self.baseline = None
            self.branches.clear()
            self._fast_cache.clear()
            self._requested_variables = None
            self.__dict__.pop("_behavioral_response_measurements", None)
            self._flat_file_loader_id = id(self)
            try:
                super().build_from_dataset()
            finally:
                self._flat_file_loader_id = None
                self.branches.clear()
                self.baseline = baseline
                if registered_baseline:
                    self.branches["baseline"] = baseline

        def set_input(self, variable_name, period, value):
            # Core copies attributes onto clones. Only the loader itself
            # should discard state, once the outer input handler has returned.
            if getattr(self, "_flat_file_loader_id", None) != id(self) or getattr(
                self, "_user_input_contexts", ()
            ):
                return super().set_input(variable_name, period, value)
            if _has_custom_input_handler(
                self.tax_benefit_system.variables.get(variable_name)
            ):
                # US branch cloning and formulas read this metadata before
                # Core would normally populate it at the end of construction.
                self.input_variables = sorted(
                    {name for name, _, _ in self._user_input_keys}
                )
            calculations_started = self._calculations_started
            try:
                return super().set_input(variable_name, period, value)
            finally:
                # Branches are snapshots and a handler can calculate on one
                # without starting any calculation on the loader.
                self.branches.clear()
                self.__dict__.pop("_behavioral_response_measurements", None)
                if self._calculations_started != calculations_started:
                    self.drop_computed_arrays()
                    self._requested_variables = None
                    # SPM receipts live on the provider, outside Core's caches.
                    provider = self.tax_benefit_system.spm_forecast_provider
                    self.tax_benefit_system.spm_forecast_provider = provider.snapshot()
                    self._record_county_input_types()

    microsim = FlatFileMicrosimulation(
        dataset=Dataset.from_dataframe(people, year),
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
    microsim.policyengine_bundle["flat_file"] = {
        "year": year,
        "state": None if state is None else _state_fips(state),
        "sha256": _digest(microsim.dataset.load(), microsim),
    }
    microsim.policyengine_bundle["spm"] = dict(microsim.spm_config)
    return microsim
