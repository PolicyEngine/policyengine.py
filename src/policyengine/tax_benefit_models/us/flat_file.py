"""Run a researcher's own flat file through the bundled US model.

A flat file holds one row per person, as a survey extract does. A simulated
instrument runs the same people through each state's rules, so moving the file
to a state has to carry everything that depends on the state: a stored county or
state label from the old state would otherwise contradict the new ``state_fips``.

``prepare_flat_file`` does that work and checks the file first, because a missing
column does not fail on its own: without ``state_fips`` every household runs as
California. It names columns ``variable__period`` and puts each person's
groups on their own row.
"""

import hashlib
import logging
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
# Geography finer than a state, and what the model derives from it. Neither means
# anything in another state.
LOCAL_GEOGRAPHY = (
    "average_home_energy_use_in_state",
    "block_geoid",
    "cbsa_code",
    "congressional_district_geoid",
    "county",
    "county_fips",
    "county_str",
    "in_ny_mctd_zone_2",
    "in_nyc",
    "is_on_tribal_land",
    "is_rural",
    "medicaid_rating_area",
    "place_fips",
    "puma",
    "safmr_used_for_hcv",
    "sldl",
    "sldu",
    "small_area_fair_market_rent",
    "spm_unit_geographic_adjustment",
    "three_digit_zip_code",
    "tract_geoid",
    "vtd",
    "zcta",
    "zip_code",
)
# What the model derives from the state. A stored value hides the formula, so
# these never reach a run. The model names its in-state flags by postal code.
DERIVED_FROM_STATE = frozenset(
    {
        "first_county_in_state",
        "spm_unit_state_fips",
        "state_group",
        "state_group_str",
        "tax_unit_state",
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
STORED_ID_RANGE = np.iinfo(np.int32)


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


def _with_periods(people: pd.DataFrame, year: int, variables) -> pd.DataFrame:
    """Use the loader's period parser so aliases cannot overwrite an input."""

    def column_name(column):
        name, separator, suffix = str(column).partition("__")
        if not separator:
            suffix = str(year)
        if name not in variables:
            return f"{name}__{suffix}"
        try:
            period = periods.period(suffix)
        except ValueError as error:
            raise ValueError(f"{column} has an invalid period.") from error
        if name in ANNUAL_INPUTS and (
            period.unit != periods.YEAR or period != period.this_year
        ):
            raise ValueError(f"{column} needs a calendar-year period.")
        if variables[name].definition_period == periods.ETERNITY:
            suffix = ETERNITY
        else:
            suffix = str(period)
        return f"{name}__{suffix}"

    frame = people.rename(columns=column_name)
    repeated = frame.columns[frame.columns.duplicated()].unique().tolist()
    if repeated:
        raise ValueError(
            f"The file gives {', '.join(repeated)} more than once. Keep one column "
            "for each variable and period."
        )
    return frame


def _without_unknown_columns(frame: pd.DataFrame, variables) -> pd.DataFrame:
    """Drop columns the model cannot read, and say so."""
    unknown = [
        column for column in frame.columns if _variable_of(column) not in variables
    ]
    if unknown:
        listed = ", ".join(unknown[:LISTED_COLUMNS])
        more = len(unknown) - LISTED_COLUMNS
        logging.warning(
            f"The run ignores {len(unknown)} column(s) that name no PolicyEngine "
            f"variable: {listed}{f' and {more} more' if more > 0 else ''}."
        )
    return frame.drop(columns=unknown)


def _id_values(values: pd.Series, name: str) -> pd.Series:
    """IDs as integers, the only form the model stores.

    The model stores them in 32 bits, so anything else takes its place in the
    file instead.
    """
    if values.isna().any():
        raise ValueError(f"{name} has blanks. Every row needs one.")
    whole_numbers = pd.api.types.is_integer_dtype(values) or (
        pd.api.types.is_float_dtype(values) and values.mod(1).eq(0).all()
    )
    if whole_numbers:
        if values.between(STORED_ID_RANGE.min, STORED_ID_RANGE.max).all():
            return values.astype("int64")
        logging.warning(
            f"{name} holds values too large to store, so the run numbers them in "
            "file order."
        )
    elif values.astype("string").str.strip().eq("").any():
        raise ValueError(f"{name} has blanks. Every row needs one.")
    return pd.Series(pd.factorize(values)[0], index=values.index)


def _in_file_order(ids: pd.Series) -> pd.Series:
    """Number groups in the order the file first names them.

    The loader sorts groups by membership ID. Numbering memberships this way
    makes results follow each group's first appearance in the file.
    """
    return pd.Series(pd.factorize(ids)[0], index=ids.index)


def _with_person_level_ids(frame: pd.DataFrame, year: int) -> pd.DataFrame:
    """Put each person's ID and group memberships on their own row.

    ``{group}_id`` keeps the file's own IDs, so results merge back on them.
    """
    memberships = {}
    for group in GROUP_ENTITIES:
        columns = _id_columns(frame, f"{group}_id", year) + _id_columns(
            frame, f"person_{group}_id", year
        )
        if columns:
            ids = _id_values(frame[columns[0]], columns[0])
            membership = _in_file_order(ids)
            for column in columns[1:]:
                if not _in_file_order(_id_values(frame[column], column)).equals(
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
        persons = _id_values(frame[person_columns[0]], "person_id")
        if persons.duplicated().any():
            raise ValueError("person_id repeats. A flat file holds one row per person.")
        for column in person_columns[1:]:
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
        if name in ID_VARIABLES:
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


def _warn_about_unknown_counties(frame: pd.DataFrame) -> None:
    """Say when a code names no county, because the model falls back silently."""
    from policyengine_us.tools.geography.county_helpers import (
        load_county_fips_dataset,
    )

    held = set()
    for column in _columns_of(frame, "county_fips"):
        held |= set(frame[column].unique()) - {""}
    unknown = held - set(load_county_fips_dataset()["county_fips"]) if held else held
    if unknown:
        logging.warning(
            f"county_fips holds {len(unknown)} code(s) that name no county, such as "
            f"{min(unknown)}. Those households use the first county in their state "
            "for county-keyed rules."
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


def _in_state(frame: pd.DataFrame, fips: int, year: int) -> pd.DataFrame:
    """Move every household to one state, in every year the file holds."""
    years = {year}
    for column in frame:
        period = periods.period(column.split("__", 1)[1])
        if period.unit != periods.ETERNITY:
            years.update(range(period.start.year, period.stop.year + 1))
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


def _require_coherent_geography(frame: pd.DataFrame, year: int) -> None:
    """Check a file that keeps its own states, since nothing moves them here."""
    required_years = {year, *map(_year_of, _columns_of(frame, "age"))}
    dated_columns = [
        column
        for name in ("state_fips", *STATE_NAMING_GEOGRAPHY, *STATE_LABELS)
        for column in _columns_of(frame, name)
    ]
    read_years = required_years.union(map(_year_of, dated_columns))
    for read_year in sorted(read_years):
        state = _value_at(frame, "state_fips", read_year)
        if state is None:
            if read_year in required_years:
                raise ValueError(
                    f"The file has no state_fips for {read_year}, so every household "
                    "would run as California. Add the column, or pass state= to run "
                    "them all in one state."
                )
            continue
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
        for column in _columns_of(frame, label):
            state = _value_at(frame, "state_fips", _year_of(column))
            if (
                state is not None
                and frame[column].astype(str).ne(state.map(POSTAL_BY_FIPS)).any()
            ):
                raise ValueError(
                    f"Some rows hold a {label} that disagrees with state_fips. "
                    "Correct them, or pass state= to run the file in one state."
                )


def _digest(frame: pd.DataFrame) -> str:
    """A fingerprint of a prepared frame, whatever order its columns take."""
    ordered = frame[sorted(frame.columns)]
    rows = pd.util.hash_pandas_object(ordered, index=False).to_numpy().tobytes()
    return hashlib.sha256("|".join(ordered.columns).encode() + rows).hexdigest()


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
            optional. The run ignores columns that name no variable, and logs
            them. Stored copies of what the model derives from the state, such
            as ``state_group``, leave too, so the formulas run.
        year: The year the file describes. A column without a period holds that
            year's value.
        state: A postal code or FIPS code to run every household in. It applies
            to every year the file holds and clears stored state labels and
            geography such as county, ZIP and tract. Leave it unset to keep the
            file's own ``state_fips``, which then has to agree with those columns.

    Returns:
        A new frame, leaving ``people`` as it was. Results come back with
        groups in the order the file first names them.
    """
    from policyengine_us.system import system

    if people.empty:
        raise ValueError("The file has no rows.")
    frame = _with_periods(people, year, system.variables)
    frame = _without_unknown_columns(frame, system.variables)
    if state is not None:
        frame = _in_state(frame, _state_fips(state), year)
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
    frame = _with_person_level_ids(frame, year)
    _require_groups_within_households(frame, year)
    if state is None:
        for column in _columns_of(frame, "state_fips"):
            try:
                frame[column] = frame[column].map(_state_fips)
            except (TypeError, ValueError) as error:
                raise ValueError(f"Invalid state_fips in {column}: {error}") from error
        frame = _with_text_counties(frame)
        _require_coherent_geography(frame, year)
        _warn_about_unknown_counties(frame)
    _require_group_values_agree(frame, year, system.variables)
    return frame


def flat_file_microsimulation(
    people: pd.DataFrame,
    *,
    year: int,
    state: Optional[Union[str, int]] = None,
    spm: Optional[Union[SPMSelection, dict[str, object]]] = None,
    **kwargs,
):
    """Build a bundled ``Microsimulation`` over a researcher's own flat file.

    A file moved to a ``state`` has no county, so county-keyed rules use the
    first county in that state, and SPM thresholds need
    ``spm={"geography_kind": "national"}``.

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
        fingerprint of the prepared frame's column names and row hashes.
    """
    from policyengine_core.data import Dataset
    from policyengine_us import Microsimulation

    if "dataset" in kwargs:
        raise ValueError("flat_file_microsimulation builds its dataset from `people`.")

    prepared = prepare_flat_file(people, year=year, state=state)
    microsim = Microsimulation(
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
    microsim.policyengine_bundle["flat_file"] = {
        "year": year,
        "state": None if state is None else _state_fips(state),
        "sha256": _digest(prepared),
    }
    microsim.policyengine_bundle["spm"] = dict(microsim.spm_config)
    return microsim
