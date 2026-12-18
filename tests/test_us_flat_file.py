"""A researcher's flat file runs through the pinned US model, state by state."""

import logging
import re
import sys
from copy import copy
from inspect import getsource
from types import ModuleType

import numpy as np
import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytest.importorskip("policyengine_us")

from policyengine_core import periods  # noqa: E402
from policyengine_core.data import Dataset  # noqa: E402
from policyengine_core.model_api import Enum as ModelEnum  # noqa: E402
from policyengine_core.model_api import Variable  # noqa: E402
from policyengine_us import Microsimulation  # noqa: E402
from policyengine_us.entities import Person, TaxUnit  # noqa: E402
from policyengine_us.model_api import STATES  # noqa: E402
from policyengine_us.system import CountryTaxBenefitSystem  # noqa: E402
from policyengine_us.system import system as us_system  # noqa: E402
from policyengine_us.variables.gov.states.ks.dcf.ccap.ks_ccap_provider_type import (  # noqa: E402
    KSCCAPProviderType,
)

import policyengine as pe  # noqa: E402
from policyengine.countries.us.data import US_STATE_FIPS  # noqa: E402
from policyengine.tax_benefit_models.us._state_classification import (  # noqa: E402
    STATE_ASSIGNMENT_REPORTED_BENEFITS,
)
from policyengine.tax_benefit_models.us.flat_file import (  # noqa: E402
    DERIVED_FROM_STATE,
    ENTITY_ID_REFERENCES,
    ID_VARIABLES,
    LOCAL_GEOGRAPHY,
    STATE_ASSIGNMENT_OVERRIDES,
    STATE_LABELS,
    _bundled_override_signatures,
    _county_text,
    _enum_definition,
    _matches_bundled_override,
    _override_dependency_closure,
    prepare_flat_file,
)

YEAR = 2024
NATIONAL_SPM = {"geography_kind": "national"}
MISSISSIPPI = 28
LOS_ANGELES_COUNTY = "06037"
GROUP_COLUMNS = (
    "household_id",
    "tax_unit_id",
    "spm_unit_id",
    "family_id",
    "marital_unit_id",
)


def survey() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4, 5, 6, 7],
            "household_id": [1, 1, 2, 2, 2, 2, 3],
            "tax_unit_id": [1, 1, 2, 2, 2, 2, 3],
            "spm_unit_id": [1, 1, 2, 2, 2, 2, 3],
            "family_id": [1, 1, 2, 2, 2, 2, 3],
            "marital_unit_id": [1, 1, 2, 2, 4, 5, 6],
            "age": [35, 5, 41, 39, 12, 9, 67],
            "employment_income": [20000, 0, 45000, 10000, 0, 0, 12000],
            "household_weight": [1000, 1000, 500, 500, 500, 500, 2000],
        }
    )


def one_person_households(ages):
    return pd.DataFrame(
        {**{column: range(len(ages)) for column in GROUP_COLUMNS}, "age": ages}
    )


def in_state(frame: pd.DataFrame, fips: int = 6) -> pd.DataFrame:
    return frame.assign(state_fips=fips)


class TestPreparedColumns:
    def test_leaves_the_input_alone(self):
        people = in_state(survey())
        before = people.copy()
        prepare_flat_file(people, year=YEAR, state="MS")
        pd.testing.assert_frame_equal(people, before)

    def test_bare_columns_take_the_year(self):
        prepared = prepare_flat_file(in_state(survey()), year=YEAR)
        assert f"age__{YEAR}" in prepared.columns
        assert "age" not in prepared.columns

    def test_a_period_stays_on_its_column(self):
        people = in_state(survey()).assign(is_household_head__ETERNITY=False)
        prepared = prepare_flat_file(people, year=YEAR)
        assert "is_household_head__ETERNITY" in prepared.columns

    def test_annual_period_aliases_are_canonicalized(self):
        people = in_state(survey()).rename(columns={"age": f"age__year:{YEAR}"})
        prepared = prepare_flat_file(people, year=YEAR)
        assert f"age__{YEAR}" in prepared.columns

    def test_group_ids_stay_the_files_own(self):
        prepared = prepare_flat_file(in_state(survey()), year=YEAR)
        for column in GROUP_COLUMNS:
            assert prepared[f"{column}__{YEAR}"].tolist() == survey()[column].tolist()

    def test_memberships_number_groups_in_file_order(self):
        people = in_state(survey()).assign(household_id=[9, 9, 3, 3, 3, 3, 7])
        prepared = prepare_flat_file(people, year=YEAR)
        assert prepared[f"person_household_id__{YEAR}"].tolist() == [
            0,
            0,
            1,
            1,
            1,
            1,
            2,
        ]
        assert prepared[f"household_id__{YEAR}"].tolist() == [9, 9, 3, 3, 3, 3, 7]

    def test_family_membership_labels_use_the_alias_dtype(self):
        people = in_state(survey()).assign(
            person_family_id=[16_777_217, 16_777_217, 19, 19, 19, 19, 4]
        )
        prepared = prepare_flat_file(people, year=YEAR)
        assert prepared[f"family_id__{YEAR}"].tolist() == people.family_id.tolist()
        assert prepared[f"person_family_id__{YEAR}"].tolist() == [0, 0, 1, 1, 1, 1, 2]

    def test_whole_number_float_ids_keep_their_values(self):
        people = in_state(survey()).astype({"household_id": float})
        prepared = prepare_flat_file(people, year=YEAR)
        assert prepared[f"household_id__{YEAR}"].tolist() == (
            survey()["household_id"].tolist()
        )

    def test_object_columns_keep_whole_number_ids(self):
        ids = pd.Series([1, 1, 0.0, 0.0, 0.0, 0.0, -7], dtype=object)
        people = in_state(survey()).assign(household_id=ids)
        prepared = prepare_flat_file(people, year=YEAR)
        assert prepared[f"household_id__{YEAR}"].tolist() == ids.tolist()

    def test_an_export_cannot_give_conflicting_id_values(self):
        people = in_state(survey()).assign(
            household_id__ETERNITY=lambda frame: frame.household_id + 10
        )
        with pytest.raises(ValueError, match="household_id__ETERNITY"):
            prepare_flat_file(people, year=YEAR)

    def test_other_year_group_ids_must_agree_regardless_of_column_order(self):
        people = in_state(survey()).assign(
            **{f"household_id__{YEAR + 1}": survey().household_id + 10}
        )
        with pytest.raises(ValueError, match=f"household_id__{YEAR + 1}"):
            prepare_flat_file(people.iloc[:, ::-1], year=YEAR)

    def test_annual_id_aliases_agree_across_dtypes(self):
        people = in_state(survey()).assign(
            **{
                f"person_id__year:{YEAR - 1}": survey().person_id.astype("int32"),
                f"household_id__year:{YEAR - 1}": survey().household_id.astype("int32"),
            }
        )
        prepared = prepare_flat_file(people, year=YEAR)
        for column in ("person_id", *GROUP_COLUMNS):
            assert prepared[f"{column}__{YEAR - 1}"].tolist() == people[column].tolist()

    def test_a_person_id_is_optional(self):
        people = in_state(survey()).drop(columns="person_id")
        prepared = prepare_flat_file(people, year=YEAR)
        assert prepared[f"person_id__{YEAR}"].nunique() == len(people)

    def test_unknown_columns_leave_with_a_log(self, caplog):
        people = in_state(survey()).assign(**{"survey_stratum": 3, "foo__bar__2024": 1})
        with caplog.at_level(logging.WARNING):
            prepared = prepare_flat_file(people, year=YEAR)
        assert "survey_stratum" in caplog.text
        assert "foo__bar__2024" in caplog.text
        assert not any("foo" in column for column in prepared)

    def test_unknown_columns_can_share_a_variable_and_period(self, caplog):
        people = in_state(survey()).assign(
            survey_stratum=3, **{f"survey_stratum__{YEAR}": 4}
        )
        prepared = prepare_flat_file(people, year=YEAR)
        assert "ignores 2 column(s)" in caplog.text
        assert f"survey_stratum, survey_stratum__{YEAR}" in caplog.text
        assert not any(column.startswith("survey_stratum") for column in prepared)

    @pytest.mark.parametrize(
        "value, text",
        [
            (6037, LOS_ANGELES_COUNTY),
            (6037.0, LOS_ANGELES_COUNTY),
            ("6037", LOS_ANGELES_COUNTY),
            (LOS_ANGELES_COUNTY, LOS_ANGELES_COUNTY),
            (np.nan, ""),
            ("", ""),
            ("  ", ""),
        ],
    )
    def test_a_county_becomes_five_digit_text(self, value, text):
        people = in_state(survey()).assign(county_fips=value)
        prepared = prepare_flat_file(people, year=YEAR)
        assert set(prepared[f"county_fips__{YEAR}"]) == {text}


class TestRefusals:
    def test_no_rows(self):
        with pytest.raises(ValueError, match="no rows"):
            prepare_flat_file(survey().iloc[:0], year=YEAR, state="MS")

    @pytest.mark.parametrize("column", GROUP_COLUMNS)
    def test_a_missing_group_names_its_column(self, column):
        people = in_state(survey()).drop(columns=column)
        with pytest.raises(ValueError, match=column):
            prepare_flat_file(people, year=YEAR)

    def test_a_blank_id(self):
        people = in_state(survey()).astype({"household_id": float})
        people.loc[0, "household_id"] = np.nan
        with pytest.raises(ValueError, match="blanks"):
            prepare_flat_file(people, year=YEAR)

    def test_a_blank_text_id(self):
        people = in_state(survey()).assign(household_id=" ")
        with pytest.raises(ValueError, match="household_id.*blanks"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize(
        "labels", [["A-17", "B-02", "C-99"], ["101", "102", "103"]]
    )
    def test_text_ids_require_numeric_labels(self, labels):
        people = in_state(one_person_households([30, 40, 50])).assign(
            tax_unit_id=labels
        )
        with pytest.raises(ValueError, match="tax_unit_id.*ngroup"):
            prepare_flat_file(people, year=YEAR)

    def test_boolean_ids_are_refused(self):
        people = in_state(survey()).assign(person_id=True)
        with pytest.raises(ValueError, match="person_id.*Boolean"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize("offset", [2**40, -(2**63), float(2**64)])
    def test_ids_outside_the_model_integer_range_are_refused(self, offset):
        people = in_state(survey()).assign(
            household_id=survey()["household_id"] * 4096 + offset
        )
        with pytest.raises(ValueError, match="household_id.*ngroup"):
            prepare_flat_file(people, year=YEAR)

    def test_family_ids_that_lose_float_precision_are_refused(self):
        people = in_state(one_person_households([30, 40, 50])).assign(
            family_id=[16_777_216, 16_777_217, 2_147_483_647]
        )
        with pytest.raises(ValueError, match="family_id.*16[, _]?777[, _]?216.*ngroup"):
            prepare_flat_file(people, year=YEAR)

    def test_family_membership_labels_must_fit_the_alias_dtype(self):
        people = in_state(one_person_households([30])).assign(person_family_id=2**31)
        with pytest.raises(ValueError, match="person_family_id.*int32"):
            prepare_flat_file(people, year=YEAR)

    def test_alias_only_family_ids_must_also_fit_the_group_dtype(self):
        people = in_state(one_person_households([30])).drop(columns="family_id")
        people = people.assign(person_family_id=16_777_217)
        with pytest.raises(ValueError, match="person_family_id.*float32"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize("dtype", [float, object])
    def test_fractional_ids_name_their_column(self, dtype):
        ids = pd.Series([1, 1, 2.5, 2.5, 2.5, 2.5, 3], dtype=dtype)
        people = in_state(survey()).assign(household_id=ids)
        with pytest.raises(ValueError, match=f"household_id__{YEAR}.*whole numbers"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize("column", ["household_id", "person_id"])
    def test_mixed_boolean_and_numeric_ids_name_their_column(self, column):
        people = in_state(one_person_households([30, 40, 50])).assign(
            **{column: pd.Series([1, True, 9], dtype=object)}
        )
        with pytest.raises(ValueError, match=f"{column}__{YEAR}.*Boolean"):
            prepare_flat_file(people, year=YEAR)

    def test_a_person_on_two_rows(self):
        people = in_state(survey()).assign(person_id=1)
        with pytest.raises(ValueError, match="one row per person"):
            prepare_flat_file(people, year=YEAR)

    def test_no_age(self):
        with pytest.raises(ValueError, match="age"):
            prepare_flat_file(in_state(survey()).drop(columns="age"), year=YEAR)

    def test_an_age_only_from_later_years(self):
        people = in_state(survey()).rename(columns={"age": f"age__{YEAR + 1}"})
        with pytest.raises(ValueError, match="age"):
            prepare_flat_file(people, year=YEAR)

    def test_a_variable_given_twice(self):
        people = in_state(survey()).assign(**{f"age__{YEAR}": 40})
        with pytest.raises(ValueError, match="more than once"):
            prepare_flat_file(people, year=YEAR)

    def test_a_variable_given_twice_using_period_aliases(self):
        people = in_state(survey()).assign(**{f"age__year:{YEAR}": 40})
        with pytest.raises(ValueError, match="more than once"):
            prepare_flat_file(people, year=YEAR)

    def test_permanent_inputs_cannot_have_two_dated_copies(self):
        people = in_state(survey()).assign(
            is_household_head__2024=True, is_household_head__2025=False
        )
        with pytest.raises(ValueError, match="more than once"):
            prepare_flat_file(people, year=YEAR)

    def test_a_month_span_and_calendar_year_cannot_share_a_storage_key(self):
        people = in_state(survey()).assign(
            snap__2024=120, **{"snap__month:2024-01:12": 240}
        )
        with pytest.raises(ValueError, match="more than once"):
            prepare_flat_file(people, year=YEAR)

    def test_a_blank_age_is_refused_before_loading(self):
        people = in_state(survey()).astype({"age": "Int64"})
        people.loc[0, "age"] = pd.NA
        with pytest.raises(ValueError, match="finite age"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize("age", [1e100, -1e100, 40 + 1j])
    def test_ages_must_stay_real_and_finite_in_model_storage(self, age):
        people = in_state(one_person_households([age]))
        with pytest.raises(ValueError, match="age__2024.*finite age in model storage"):
            prepare_flat_file(people, year=YEAR)

    def test_no_state(self):
        with pytest.raises(ValueError, match="California"):
            prepare_flat_file(survey(), year=YEAR)

    def test_a_state_that_does_not_exist(self):
        with pytest.raises(ValueError, match="99"):
            prepare_flat_file(in_state(survey(), 99), year=YEAR)

    @pytest.mark.parametrize("state", ["ZZ", 99, "", True, np.bool_(True)])
    def test_a_requested_state_that_does_not_exist(self, state):
        with pytest.raises(ValueError, match="postal code"):
            prepare_flat_file(survey(), year=YEAR, state=state)

    def test_a_household_across_states(self):
        people = in_state(survey())
        people.loc[0, "state_fips"] = MISSISSIPPI
        with pytest.raises(ValueError, match="state_fips"):
            prepare_flat_file(people, year=YEAR)

    def test_a_group_numbered_within_its_household(self):
        people = in_state(survey()).assign(tax_unit_id=1)
        with pytest.raises(ValueError, match="tax_unit_id values span"):
            prepare_flat_file(people, year=YEAR)

    def test_a_tax_unit_cannot_span_spm_units_in_one_household(self):
        people = in_state(one_person_households([30, 40]), US_STATE_FIPS["MI"]).assign(
            household_id=1, tax_unit_id=1
        )
        with pytest.raises(ValueError, match="tax_unit_id.*spm_unit"):
            prepare_flat_file(people, year=YEAR)

    def test_conflicting_memberships_are_refused(self):
        people = in_state(survey()).assign(person_household_id=survey().person_id)
        with pytest.raises(ValueError, match="disagree on group membership"):
            prepare_flat_file(people, year=YEAR)

    def test_a_household_value_that_varies_within_the_household(self):
        people = in_state(survey())
        people.loc[0, "household_weight"] = 7
        with pytest.raises(ValueError, match="household_weight"):
            prepare_flat_file(people, year=YEAR)

    def test_a_blank_group_value_cannot_hide_another_members_value(self):
        people = in_state(survey()).astype({"household_weight": float})
        people.loc[0, "household_weight"] = np.nan
        with pytest.raises(ValueError, match="disagree on household_weight"):
            prepare_flat_file(people, year=YEAR)

    def test_object_columns_compare_their_text_representation(self):
        people = in_state(survey()).assign(
            # These values compare equal as Python numbers but store different text.
            snap_utility_region_str=pd.Series([101, 101.0, 1, 1, 1, 1, 2], dtype=object)
        )
        with pytest.raises(ValueError, match="disagree on snap_utility_region_str"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize(
        "column, value",
        [
            ("county_fips", LOS_ANGELES_COUNTY),
            ("county_fips", 6037),
            ("tract_geoid", "06037101110"),
            ("tract_geoid", 6037101110),
            ("block_geoid", "060371011101000"),
            ("congressional_district_geoid", 634),
        ],
    )
    def test_geography_outside_its_state(self, column, value):
        people = in_state(survey(), MISSISSIPPI).assign(**{column: value})
        with pytest.raises(ValueError, match=f"{column} outside"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize("year", [YEAR + 1, YEAR - 1])
    def test_a_county_from_another_year_outside_its_state(self, year):
        people = in_state(survey(), MISSISSIPPI).assign(
            **{f"county_fips__{year}": LOS_ANGELES_COUNTY}
        )
        with pytest.raises(ValueError, match="county_fips"):
            prepare_flat_file(people, year=YEAR)

    @pytest.mark.parametrize(
        ("column", "value"),
        [
            ("state_code", "CA"),
            ("state_code_str", "CA"),
            ("state_name", "CA"),
            ("county", "LOS_ANGELES_COUNTY_CA"),
            ("county_str", "Los Angeles County, CA"),
        ],
    )
    def test_recorded_geography_refuses_even_matching_labels(self, column, value):
        people = in_state(survey()).assign(**{column: value})
        with pytest.raises(ValueError, match=f"{column}.*state_fips.*county_fips"):
            prepare_flat_file(people, year=YEAR)

    def test_a_malformed_county(self):
        people = in_state(survey()).assign(county_fips="Los Angeles")
        with pytest.raises(ValueError, match="county_fips"):
            prepare_flat_file(people, year=YEAR)

    def test_a_code_that_names_no_county_gets_a_warning(self, caplog):
        people = in_state(survey()).assign(county_fips="06999")
        with caplog.at_level(logging.WARNING):
            prepare_flat_file(people, year=YEAR)
        assert "name no county" in caplog.text

    def test_a_state_move_drops_old_fips_before_warning(self, caplog):
        people = in_state(survey()).assign(county_fips="06999")
        with caplog.at_level(logging.WARNING):
            prepare_flat_file(people, year=YEAR, state="MS")
        assert "name no county" not in caplog.text

    def test_a_real_county_stays_quiet(self, caplog):
        people = in_state(survey()).assign(county_fips=LOS_ANGELES_COUNTY)
        with caplog.at_level(logging.WARNING):
            prepare_flat_file(people, year=YEAR)
        assert "name no county" not in caplog.text


class TestMovingToAState:
    def test_a_file_may_start_with_no_state(self):
        prepared = prepare_flat_file(survey(), year=YEAR, state="MS")
        assert set(prepared[f"state_fips__{YEAR}"]) == {MISSISSIPPI}

    def test_postal_code_and_fips_agree(self):
        pd.testing.assert_frame_equal(
            prepare_flat_file(survey(), year=YEAR, state="ms"),
            prepare_flat_file(survey(), year=YEAR, state=MISSISSIPPI),
        )

    def test_text_fips_agrees_with_numeric_fips(self):
        pd.testing.assert_frame_equal(
            prepare_flat_file(in_state(survey(), "06"), year=YEAR),
            prepare_flat_file(survey(), year=YEAR, state="06"),
        )

    def test_every_year_moves(self):
        people = in_state(survey()).assign(
            **{f"state_fips__{year}": 6 for year in (YEAR, YEAR + 1, YEAR + 2)}
        )
        people = people.drop(columns="state_fips")
        prepared = prepare_flat_file(people, year=YEAR, state="MS")
        columns = [column for column in prepared if column.startswith("state_fips")]
        assert len(columns) == 3
        assert set(prepared[columns].to_numpy().ravel()) == {MISSISSIPPI}

    def test_preparing_a_moved_file_with_several_years_again_keeps_its_inputs(self):
        people = survey().assign(state_fips__2025=6)
        moved = prepare_flat_file(people, year=YEAR, state="MS")
        pd.testing.assert_frame_equal(moved, prepare_flat_file(moved, year=YEAR))

    def test_a_moved_file_may_hold_one_stale_county_per_person(self):
        people = survey().assign(county_fips=[f"{index:05d}" for index in range(7)])
        prepared = prepare_flat_file(people, year=YEAR, state="MS")
        assert not any(column.startswith("county_fips") for column in prepared)

    def test_a_moved_file_discards_malformed_counties(self):
        prepared = prepare_flat_file(
            survey().assign(county_fips="stale"), year=YEAR, state="MS"
        )
        assert f"county_fips__{YEAR}" not in prepared

    def test_stale_geography_leaves(self):
        stale = {f"{name}__{YEAR}": "x" for name in (*STATE_LABELS, *LOCAL_GEOGRAPHY)}
        stale.pop(f"county_fips__{YEAR}")
        prepared = prepare_flat_file(
            survey().assign(**stale, county_fips=LOS_ANGELES_COUNTY),
            year=YEAR,
            state="MS",
        )
        for name in (*STATE_LABELS, *LOCAL_GEOGRAPHY):
            assert not any(column.startswith(f"{name}__") for column in prepared)

    @pytest.mark.parametrize("state", [None, "AK"])
    def test_stored_state_results_leave_whichever_state_runs(self, state, caplog):
        names = sorted(DERIVED_FROM_STATE.union(STATES))
        stale = {f"{name}__{YEAR}": "x" for name in names}
        prepared = prepare_flat_file(
            in_state(survey()).assign(**stale), year=YEAR, state=state
        )
        for name in names:
            assert f"{name}__{YEAR}" not in prepared.columns
        assert "state-derived" in caplog.text
        assert "snap_state_using_standard_utility_allowance" in caplog.text


def test_assignment_classifies_pure_geography_and_local_tax_inputs():
    residence = {
        "block_geoid",
        "cbsa_code",
        "congressional_district_geoid",
        "county_fips",
        "pa_philadelphia_wage_tax_resident",
        "place_fips",
        "puma",
        "sldl",
        "sldu",
        "tract_geoid",
        "vtd",
        "zcta",
    }
    retained = {
        "co_denver_employee_occupational_privilege_tax_months": 1,
        "co_glendale_employee_occupational_privilege_tax_months": 1,
        "co_greenwood_village_employee_occupational_privilege_tax_months": 1,
        "co_sheridan_employee_occupational_privilege_tax_months": 1,
        "mo_kansas_city_earnings_tax_taxable_earnings": 100,
        "mo_st_louis_earnings_tax_credit": 10,
        "mo_st_louis_earnings_tax_taxable_earnings": 100,
        "pa_philadelphia_wage_tax_reduced_rate_eligible": True,
        "pa_philadelphia_wage_tax_taxable_wages": 100,
    }
    pure_location_or_tax_inputs = {
        name
        for name, variable in us_system.variables.items()
        if variable.is_input_variable()
        and (module := variable.module_name or "").startswith("input.")
        and (module == "input.geography" or name.split("_")[0].upper() in STATES)
    }
    assert pure_location_or_tax_inputs == residence.union(retained, {"state_fips"})

    people = survey().assign(
        state_fips=6, **dict.fromkeys(residence, "old location"), **retained
    )
    prepared = prepare_flat_file(people, year=YEAR, state="MS")
    assert set(prepared[f"state_fips__{YEAR}"]) == {MISSISSIPPI}
    assert all(f"{name}__{YEAR}" not in prepared for name in residence)
    for name, value in retained.items():
        assert prepared[f"{name}__{YEAR}"].eq(value).all()


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.integers(min_value=1, max_value=99_999))
def test_any_county_code_reads_the_same_as_text_or_number(code):
    """County codes survive whichever form read_csv left them in."""
    padded = f"{code:05d}"
    assert _county_text(code) == _county_text(float(code)) == _county_text(padded)
    assert _county_text(padded) == padded


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.sampled_from(sorted(US_STATE_FIPS)),
    st.sampled_from(sorted(US_STATE_FIPS)),
)
def test_moving_a_file_twice_lands_where_moving_it_once_does(first, second):
    """Preparation forgets the old state entirely, and keeps everything else."""
    once = prepare_flat_file(survey(), year=YEAR, state=second)
    twice = prepare_flat_file(
        prepare_flat_file(survey(), year=YEAR, state=first),
        year=YEAR,
        state=second,
    )
    pd.testing.assert_frame_equal(once[sorted(once)], twice[sorted(twice)])


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.sampled_from(sorted(US_STATE_FIPS)))
def test_a_prepared_file_prepares_to_itself(state):
    """Preparing a file with its own state changes nothing."""
    prepared = prepare_flat_file(survey(), year=YEAR, state=state)
    again = prepare_flat_file(prepared, year=YEAR)
    pd.testing.assert_frame_equal(prepared[sorted(prepared)], again[sorted(again)])


def test_a_recorded_panel_reprepares_with_equivalent_geography():
    people = survey().assign(
        **{
            "state_fips__year:2023": "06",
            "state_fips__year:2024": 6,
            "county_fips__year:2023": 6037.0,
            "county_fips__year:2024": LOS_ANGELES_COUNTY,
        }
    )
    prepared = prepare_flat_file(people, year=YEAR)
    for year in (YEAR - 1, YEAR):
        assert set(prepared[f"state_fips__{year}"]) == {6}
        assert set(prepared[f"county_fips__{year}"]) == {LOS_ANGELES_COUNTY}
    again = prepare_flat_file(prepared, year=YEAR)
    pd.testing.assert_frame_equal(prepared[sorted(prepared)], again[sorted(again)])


@pytest.mark.parametrize("location_year", [YEAR - 1, YEAR])
def test_one_recorded_location_applies_to_every_covered_year(location_year):
    people = (
        survey()
        .rename(columns={"age": "age__2023"})
        .assign(
            **{f"state_fips__{location_year}": 6, f"county_fips__{location_year}": 6037}
        )
    )
    prepared = prepare_flat_file(people, year=YEAR)
    for year in (YEAR - 1, YEAR):
        assert set(prepared[f"state_fips__{year}"]) == {6}
        assert set(prepared[f"county_fips__{year}"]) == {LOS_ANGELES_COUNTY}


@pytest.mark.parametrize(
    ("column", "older", "newer"),
    [("state_fips", 6, 28), ("county_fips", "06037", "06001"), ("zip_code", 1, 2)],
)
def test_recorded_location_must_stay_fixed(column, older, newer):
    people = in_state(survey()).assign(**{column: newer, f"{column}__2023": older})
    with pytest.raises(ValueError, match=column):
        prepare_flat_file(people, year=YEAR)


@pytest.mark.parametrize(
    "span", ["month:2024-01:12", "month:2024-02:12", "month:2024-01:2", "2024"]
)
def test_a_snap_span_is_refused_during_preparation(span):
    column = f"snap__{span}"
    people = in_state(one_person_households([40])).assign(**{column: 120})
    with pytest.raises(ValueError, match=f"{column} needs one column per month"):
        pe.us.prepare_flat_file(people, year=YEAR)


def test_an_annual_input_cannot_be_loaded_under_a_month_key():
    people = in_state(one_person_households([40])).assign(
        **{"employment_income__2024-01": 120}
    )
    with pytest.raises(
        ValueError, match="employment_income__2024-01 needs a year period"
    ):
        prepare_flat_file(people, year=YEAR)


@pytest.mark.parametrize("span", ["year:2024-02", "year:2024:2", "month:2024-01:12"])
def test_annual_spans_are_refused_during_preparation(span):
    column = f"household_weight__{span}"
    people = in_state(one_person_households([40])).assign(**{column: 120})
    with pytest.raises(ValueError, match=f"{column} needs a calendar-year period"):
        prepare_flat_file(people, year=YEAR)


def test_monthly_snap_inputs_survive_export_and_weighted_subsampling():
    monthly_snap = {"2024-01": [120, 240], "2024-02": [125, 245]}
    receives_snap = {"2024-01": [True, False], "2024-02": [False, True]}
    people = in_state(one_person_households([30, 40])).assign(
        household_weight=[100, 200],
        person_id=[101, 102],
        **{f"snap__{period}": amounts for period, amounts in monthly_snap.items()},
        **{
            f"receives_snap__{period}": flags for period, flags in receives_snap.items()
        },
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)

    def assert_monthly_inputs(household_ids):
        exported = sim.to_input_dataframe()
        assert f"person_id__{YEAR}" not in exported
        assert sim.calculate("person_id", YEAR).tolist() == [
            101 + household_id for household_id in household_ids
        ]
        for period, amounts in monthly_snap.items():
            assert f"snap__{period}" not in exported
            assert sim.calculate("snap", period).tolist() == [
                amounts[household_id] for household_id in household_ids
            ]
            flags = [
                receives_snap[period][household_id] for household_id in household_ids
            ]
            assert sim.calculate("receives_snap", period).tolist() == flags
            # Default export includes inputs without formulas such as receives_snap.
            assert exported[f"receives_snap__{period}"].tolist() == flags

    assert_monthly_inputs([0, 1])
    sim.subsample(n=1, seed=1, time_period=YEAR)
    assert sim.calculate("household_weight", YEAR).tolist() == [300]
    assert_monthly_inputs(sim.calculate("household_id", YEAR).tolist())


def test_state_assignment_drops_snap_amounts_and_keeps_stored_receipt_flags(caplog):
    people = in_state(one_person_households([40])).assign(
        **{"snap__2024-01": 120, "receives_snap__2024-01": True}
    )
    prepared = prepare_flat_file(people, year=YEAR, state="MS")
    assert "snap__2024-01" not in prepared
    assert prepared["receives_snap__2024-01"].tolist() == [True]
    assert "unaudited formula inputs: snap" in caplog.text


def test_state_assignment_drops_and_logs_supplied_eitc(caplog):
    people = in_state(one_person_households([40])).assign(eitc=100)
    prepared = prepare_flat_file(people, year=YEAR, state="MD")

    assert f"eitc__{YEAR}" not in prepared
    assert "unaudited formula inputs: eitc." in caplog.text


def test_boolean_text_preserves_household_head_and_spm_threshold():
    people = in_state(
        pd.DataFrame({**{column: [1, 1] for column in GROUP_COLUMNS}, "age": [17, 20]})
    )
    thresholds = []
    for values in ([True, False], [True, "False"], ["1", "0"], [1, 0]):
        sim = pe.us.flat_file_microsimulation(
            people.assign(is_household_head=pd.Series(values, dtype=object)),
            year=YEAR,
            spm=NATIONAL_SPM,
        )
        assert sim.calculate("is_household_head", YEAR).tolist() == [True, False]
        thresholds.append(sim.calculate("spm_unit_spm_threshold", YEAR).iloc[0])
    assert thresholds == pytest.approx([25_629.53] * 4, abs=0.01)


@pytest.mark.parametrize("token", ["unknown", "", " ", None, 2])
def test_unknown_boolean_tokens_name_the_column(token):
    people = in_state(survey()).assign(is_household_head=token)
    with pytest.raises(ValueError, match="is_household_head.*Boolean"):
        prepare_flat_file(people, year=YEAR)


def test_wrong_enum_member_cannot_select_the_kansas_provider_rate_group():
    people = one_person_households([0]).assign(
        ks_ccap_rate_group=KSCCAPProviderType.CENTER
    )
    with pytest.raises(ValueError, match="ks_ccap_rate_group.*Enum"):
        pe.us.flat_file_microsimulation(people, year=YEAR, state="KS")


@pytest.mark.parametrize("value", ["GROUP_1", 0])
def test_the_kansas_provider_rate_group_accepts_a_name_or_integer_index(value):
    people = one_person_households([0]).assign(ks_ccap_rate_group=value)
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="KS")
    assert sim.calculate("ks_ccap_rate_group", YEAR).tolist() == ["GROUP_1"]


@pytest.mark.parametrize("values", [[-1], [3], pd.Series([0], dtype=object)])
def test_invalid_enum_index_representation_names_the_column(values):
    people = one_person_households([0]).assign(ks_ccap_rate_group=values)
    with pytest.raises(ValueError, match="ks_ccap_rate_group.*(index|indices)"):
        prepare_flat_file(people, year=YEAR, state="KS")


def test_invalid_enum_name_is_refused_in_preparation():
    people = one_person_households([30]).assign(ks_ccap_rate_group="NOT_A_GROUP")
    with pytest.raises(ValueError, match="ks_ccap_rate_group.*NOT_A_GROUP"):
        prepare_flat_file(people, year=YEAR, state="KS")


@pytest.mark.parametrize("state", ["CA", "MS", "MN"])
def test_the_recipe_runs_a_csv_through_a_state(tmp_path, state):
    path = tmp_path / "your_survey.csv"
    survey().to_csv(path, index=False)
    people = pd.read_csv(path, dtype={"county_fips": str})

    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state=state, spm=NATIONAL_SPM
    )

    assert set(sim.calculate("state_code", YEAR).values) == {state}
    assert set(sim.calculate("state_code", YEAR + 1).values) == {state}
    assert 0 <= sim.calculate("is_snap_eligible", f"{YEAR}-01").mean() <= 1
    assert sim.calculate("spm_unit_spm_threshold", YEAR).sum() > 0
    assert sim.populations["household"].count == 3
    assert sim.populations["marital_unit"].count == 5
    assert sim.policyengine_bundle["runtime_dataset"] == "flat_file"
    assert sim.policyengine_bundle["spm"]["geography_kind"] == "national"
    assert sim.policyengine_bundle["flat_file"]["year"] == YEAR
    assert sim.policyengine_bundle["flat_file"]["state"] == US_STATE_FIPS[state]


def test_household_with_several_units_keeps_its_medicaid_claimant_ids():
    people = in_state(one_person_households([30, 17])).assign(
        household_id=1,
        person_id=[501, 502],
        tax_unit_id=[101, 102],
        is_tax_unit_head__2023=True,
        medicaid_claiming_tax_unit_id__2023=[0, 101],
        medicaid_uses_non_filer_rules__2023=False,
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)
    direct = Microsimulation(
        dataset=Dataset.from_dataframe(
            people.assign(tax_unit_id__2023=[101, 102]), YEAR
        )
    )

    assert sim.populations["household"].count == 1
    assert sim.populations["tax_unit"].count == sim.populations["spm_unit"].count == 2
    assert sim.calculate("tax_unit_id", YEAR - 1).tolist() == [101, 102]
    assert sim.get_array("medicaid_claiming_tax_unit_id", YEAR - 1).tolist() == [0, 101]
    assert sim.calculate("medicaid_has_known_claiming_tax_unit", YEAR - 1).tolist() == [
        False,
        True,
    ]
    expected = direct.calculate("medicaid_household_size", YEAR - 1).tolist()
    assert expected == [2, 2]
    assert sim.calculate("medicaid_household_size", YEAR - 1).tolist() == expected


@pytest.mark.parametrize("year", [2023, 2025])
@pytest.mark.parametrize("reference", [-1, 101.5, 2**32 + 101])
def test_dated_medicaid_claimant_ids_have_to_fit_the_model(year, reference):
    column = f"medicaid_claiming_tax_unit_id__{year}"
    people = in_state(one_person_households([30, 17])).assign(
        household_id=1, tax_unit_id=[101, 102], **{column: [0, reference]}
    )
    with pytest.raises(ValueError, match=column):
        prepare_flat_file(people, year=YEAR)


@pytest.mark.parametrize(
    "name, reference",
    [
        ("tax_unit_household_id", 101.5),
        ("tax_unit_household_id", 2**24 + 1),
        ("taxsim_taxsimid", 101.5),
        ("taxsim_taxsimid", 2**32 + 101),
        ("parent_1_id", 501.5),
        ("parent_2_id", "501"),
        ("ct_ui_in_loco_parentis_claimant_id", 101.5),
        ("ct_ui_in_loco_parentis_claimant_id", 2**32 + 101),
    ],
)
def test_other_entity_id_references_also_have_to_fit_the_model(name, reference):
    column = f"{name}__2023"
    people = in_state(one_person_households([30])).assign(**{column: reference})
    with pytest.raises(ValueError, match=column):
        prepare_flat_file(people, year=YEAR)


def test_parent_ids_keep_the_files_person_ids():
    people = in_state(one_person_households([40, 9])).assign(
        household_id=1,
        tax_unit_id=1,
        spm_unit_id=1,
        family_id=1,
        person_id=[501, 502],
        parent_1_id=[0, 501],
    )
    prepared = prepare_flat_file(people, year=YEAR)
    assert prepared[f"parent_1_id__{YEAR}"].tolist() == [0, 501]


def test_social_security_worker_ids_are_written_as_the_model_writes_person_ids():
    # The model links a worker by comparing this text with str(person_id), and a
    # CSV reader turns a column of whole-number IDs with blanks into floats.
    people = in_state(one_person_households([70, 68, 45])).assign(
        person_id=[501, 502, 503],
        social_security_survivors_worker_id=[np.nan, 501.0, " 502 "],
        ss_calculator_worker_id__ETERNITY=["A-1", "", "7"],
    )
    prepared = prepare_flat_file(people, year=YEAR)
    survivors = prepared[f"social_security_survivors_worker_id__{YEAR}"]
    assert survivors.tolist() == ["", "501", "502"]
    assert prepared["ss_calculator_worker_id__ETERNITY"].tolist() == ["A-1", "", "7"]
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)
    person_ids = {str(person_id) for person_id in sim.populations["person"].ids}
    linked = sim.calculate("social_security_survivors_worker_id", YEAR).tolist()
    assert linked == ["", "501", "502"]
    assert {"501", "502"} <= person_ids


def _registry_id_names(variables):
    names = set()
    for name, variable in variables.items():
        # A yes/no variable holds no ID. Idaho's Medicaid rules name theirs "id_".
        if variable.value_type is bool:
            continue
        identifier = name
        # Only the Idaho program prefix shares its spelling with the ID token.
        if (variable.module_name or "").startswith("gov.states.id."):
            identifier = name.removeprefix("id_")
        if "id" in identifier.split("_") or name == "taxsim_taxsimid":
            names.add(name)
    return names


def test_the_us_registry_classifies_every_id_named_variable():
    assert ID_VARIABLES.isdisjoint(ENTITY_ID_REFERENCES)
    assert (
        _registry_id_names(us_system.variables) == ID_VARIABLES | ENTITY_ID_REFERENCES
    )


@pytest.mark.parametrize(
    "name, example",
    [
        ("id_record", "person_id"),
        ("id_tafi_claimant_id", "id_agi"),
    ],
)
def test_the_us_registry_detects_unclassified_ids_and_references(name, example):
    variables = {**us_system.variables, name: us_system.variables[example]}
    unclassified = _registry_id_names(variables) - (ID_VARIABLES | ENTITY_ID_REFERENCES)
    assert unclassified == {name}


@pytest.mark.parametrize("zip_codes", [[77002, 77002.0], [77002.0, 77002]])
def test_mixed_numeric_zips_give_the_same_hud_amount_in_either_order(zip_codes):
    people = in_state(one_person_households([30, 40]), US_STATE_FIPS["TX"]).assign(
        household_id=1, bedrooms=2, zip_code=pd.Series(zip_codes, dtype=object)
    )
    sim = pe.us.flat_file_microsimulation(people, year=2025)
    assert sim.calculate("zip_code", 2025).tolist() == ["77002"]
    assert sim.calculate("zip_code_payment_standard", 2025).tolist() == [19_536]


@pytest.mark.parametrize("zip_codes", [[997, "997"], ["997", 997]])
def test_mixed_three_digit_zips_store_text_and_select_the_alaska_rating_area(zip_codes):
    people = in_state(one_person_households([30, 40]), US_STATE_FIPS["AK"]).assign(
        household_id=1, three_digit_zip_code=pd.Series(zip_codes, dtype=object)
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)
    assert sim.get_array("three_digit_zip_code", YEAR).tolist() == ["997"]

    clean = pe.us.flat_file_microsimulation(
        people.assign(three_digit_zip_code="997"), year=YEAR
    )
    expected = clean.calculate("medicaid_rating_area", YEAR).tolist()
    assert sim.calculate("medicaid_rating_area", YEAR).tolist() == expected
    if int(pd.__version__.split(".")[0]) >= 3 and expected == [1]:
        pytest.xfail(
            "The pinned US lookup uses chained assignment for its ZIP fallback."
        )
    assert expected == [2]


@pytest.mark.parametrize("districts", [[197, "197"], ["197", 197]])
def test_other_model_string_columns_store_the_text_used_for_group_agreement(districts):
    people = in_state(one_person_households([30, 40])).assign(
        household_id=1, vtd=pd.Series(districts, dtype=object)
    )
    prepared = prepare_flat_file(people, year=YEAR)
    assert prepared[f"vtd__{YEAR}"].tolist() == ["197", "197"]
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)
    assert sim.get_array("vtd", YEAR).tolist() == ["197"]


def test_one_person_groups_keep_their_own_values_in_any_order():
    people = pd.DataFrame(
        {
            **{column: [9, 3] for column in GROUP_COLUMNS},
            "age": [30, 40],
            "state_fips": [MISSISSIPPI, 6],
            "household_weight": [900, 100],
        }
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, spm=NATIONAL_SPM)
    assert sim.calculate("household_id", YEAR).values.tolist() == [9, 3]
    assert sim.calculate("state_code", YEAR, map_to="person").values.tolist() == [
        "MS",
        "CA",
    ]
    assert sim.calculate("household_weight", YEAR, map_to="person").values.tolist() == [
        900,
        100,
    ]


def test_results_map_to_interleaved_people_in_input_order():
    people = (
        survey()
        .iloc[[2, 0, 6, 3, 1, 4, 5]]
        .assign(
            person_id=[90, 4, 16, 2, 43, 7, 6],
            state_fips=lambda people: people["household_id"].map({1: 6, 2: 28, 3: 36}),
        )
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, spm=NATIONAL_SPM)

    assert (
        sim.calculate("person_id", YEAR).values.tolist() == people["person_id"].tolist()
    )
    assert sim.calculate("state_code", YEAR, map_to="person").values.tolist() == [
        "MS",
        "CA",
        "NY",
        "MS",
        "CA",
        "MS",
        "MS",
    ]
    assert sim.calculate("household_weight", YEAR, map_to="person").values.tolist() == (
        people["household_weight"].tolist()
    )


def test_results_merge_back_on_the_files_own_ids():
    ids = {1: 70, 2: 80, 3: 60}
    people = in_state(survey()).assign(
        household_id=survey()["household_id"].map(ids),
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, spm=NATIONAL_SPM)
    weights = pd.DataFrame(
        {
            "household_id": sim.calculate("household_id", YEAR).values,
            "weight": sim.calculate("household_weight", YEAR).values,
        }
    )
    merged = people.merge(weights, on="household_id")
    assert merged["weight"].tolist() == people["household_weight"].tolist()


def test_exact_float_ids_can_exceed_the_signed_integer_range(caplog):
    ids = [2**63, 2**64, 2**65]
    people = in_state(one_person_households([30, 40, 50])).assign(family_id=ids)
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)
    assert [int(value) for value in sim.calculate("family_id", YEAR)] == ids
    assert f"family_id__{YEAR}" not in caplog.text


def test_a_stored_state_group_does_not_set_the_poverty_guideline():
    clean = pe.us.flat_file_microsimulation(survey(), year=YEAR, state="AK")
    stale = pe.us.flat_file_microsimulation(
        survey().assign(state_group="CONTIGUOUS_US"), year=YEAR, state="AK"
    )
    period = f"{YEAR}-01"
    assert np.array_equal(
        clean.calculate("snap_fpg", period).values,
        stale.calculate("snap_fpg", period).values,
    )


def test_a_state_move_recalculates_snap_utility_allowance_and_logs_kept_inputs(caplog):
    people = one_person_households([40])
    clean = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    stale = in_state(people).assign(
        **{
            "snap_state_using_standard_utility_allowance__2024-01": True,
            "takes_up_snap_if_eligible": False,
        }
    )
    moved = pe.us.flat_file_microsimulation(stale, year=YEAR, state="MS")
    expected = clean.calculate("snap_utility_allowance", "2024-01").tolist()
    assert expected == [0]
    assert moved.calculate("snap_utility_allowance", "2024-01").tolist() == expected
    assert moved.calculate("takes_up_snap_if_eligible", YEAR).tolist() == [False]
    assert any(
        "kept government program inputs" in record.message
        and "takes_up_snap_if_eligible" in record.message
        for record in caplog.records
    )


def test_a_state_move_uses_the_recalculated_maryland_local_eitc_rate():
    people = one_person_households([40]).assign(employment_income_before_lsr=15_330)
    clean = pe.us.flat_file_microsimulation(people, year=YEAR, state="MD")
    stale = in_state(people, US_STATE_FIPS["MD"]).assign(
        county_fips="24510", md_applicable_local_tax_rate=0.032
    )
    moved = pe.us.flat_file_microsimulation(stale, year=YEAR, state="MD")
    # 2024 federal EITC is $632 - ($15,330 - $10,330) * 7.65% = $249.50.
    # The move replaces Baltimore City's 3.2% rate with Allegany County's 3.03%.
    # $249.50 * 10 * 3.03% = $75.5985, below the local tax cap of $297.86415
    # from ($15,330 - $2,299.50 standard deduction - $3,200 exemption) * 3.03%.
    expected = clean.calculate("md_local_eitc", YEAR).tolist()
    assert expected == pytest.approx([75.5985])
    assert moved.calculate("md_local_eitc", YEAR).tolist() == expected


@pytest.mark.parametrize(
    "stale_flags",
    [
        {"slcsp_family_tier_applies": True},
        {"slcsp_age_curve_applies": False},
        {"slcsp_family_tier_applies": True, "slcsp_age_curve_applies": False},
    ],
)
def test_a_state_move_recalculates_the_mississippi_benchmark_premium(stale_flags):
    # Earnings above the poverty line keep the adult out of Mississippi's
    # Medicaid coverage gap, where the model charges no benchmark premium.
    people = one_person_households([40]).assign(employment_income=30_000)
    period = f"{YEAR}-01"
    clean = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    moved = pe.us.flat_file_microsimulation(
        people.assign(
            state_fips=US_STATE_FIPS["NY"],
            **{f"{name}__{period}": value for name, value in stale_flags.items()},
        ),
        year=YEAR,
        state="MS",
    )
    expected = clean.calculate("slcsp", period).tolist()
    assert expected[0] > 0
    assert moved.calculate("slcsp", period).tolist() == pytest.approx(expected)


def test_a_state_move_keeps_philadelphia_workplace_wages_at_the_nonresident_rate():
    people = one_person_households([40]).assign(
        state_fips=US_STATE_FIPS["PA"],
        pa_philadelphia_wage_tax_taxable_wages=10_000,
        pa_philadelphia_wage_tax_resident=True,
    )
    resident = pe.us.flat_file_microsimulation(people, year=YEAR)
    moved = pe.us.flat_file_microsimulation(people, year=YEAR, state="NJ")
    variable = "local_income_tax_before_refundable_credits"
    assert resident.calculate(variable, YEAR).tolist() == pytest.approx([375])
    assert moved.calculate(variable, YEAR).tolist() == pytest.approx([344])


def test_state_assignment_recalculates_helper_selected_unemployment_tax_rates(caplog):
    default = "employer_state_unemployment_tax_default_rate"
    rate = "employer_state_unemployment_tax_rate"
    tax = "employer_total_state_unemployment_tax"
    override = "employer_state_unemployment_tax_rate_override"
    people = in_state(one_person_households([30, 40])).assign(
        employer_total_taxable_earnings_for_state_unemployment_tax=10_000,
        **{override: [-1, 0.02]},
    )
    original = pe.us.flat_file_microsimulation(people, year=YEAR)
    clean = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    old_rates = original.calculate(default, YEAR).values
    moved = pe.us.flat_file_microsimulation(
        people.assign(**{default: old_rates}), year=YEAR, state="MS"
    )

    assert old_rates.tolist() == pytest.approx([0.034, 0.034])
    assert moved.calculate(default, YEAR).tolist() == pytest.approx([0.01, 0.01])
    assert moved.calculate(override, YEAR).tolist() == pytest.approx([-1, 0.02])
    assert clean.calculate(rate, YEAR).tolist() == pytest.approx([0.01, 0.02])
    assert clean.calculate(tax, YEAR).tolist() == pytest.approx([100, 200])
    for name in (rate, tax):
        assert moved.calculate(name, YEAR).tolist() == pytest.approx(
            clean.calculate(name, YEAR).tolist()
        )
    assert default in caplog.text


def test_stale_geography_changes_nothing_after_a_move():
    """A file with stale geography runs as one that never had it."""
    stale = survey().assign(
        county_fips=LOS_ANGELES_COUNTY,
        zip_code="90001",
        state_code="CA",
        congressional_district_geoid=634,
    )
    arms = [
        pe.us.flat_file_microsimulation(people, year=YEAR, state="MS", spm=NATIONAL_SPM)
        for people in (stale, survey())
    ]
    for variable, period in [
        ("state_income_tax", YEAR),
        ("household_net_income", YEAR),
        ("is_snap_eligible", f"{YEAR}-01"),
    ]:
        first, second = (arm.calculate(variable, period).values for arm in arms)
        assert np.array_equal(first, second), variable


@pytest.mark.parametrize(
    "stale_input, value, outcome, period",
    [
        ("in_la", True, "la_general_relief_age_eligible", "2024-01"),
        ("slcsp_rating_area", 0, "slcsp_age_0", "2024-01"),
        ("slcsp_rating_area_default", 0, "slcsp_age_0", "2024-01"),
    ],
)
def test_stale_location_inputs_let_the_new_state_calculate(
    stale_input, value, outcome, period
):
    people = one_person_households([40])
    clean, moved = [
        pe.us.flat_file_microsimulation(arm, year=YEAR, state="MS", spm=NATIONAL_SPM)
        for arm in (people, people.assign(**{stale_input: value}, state_fips=6))
    ]
    assert (
        moved.calculate(outcome, period).tolist()
        == clean.calculate(outcome, period).tolist()
    )


LOCATION_INPUTS = (
    "ami",
    "ca_tanf_region1",
    "chip_federal_share",
    "ct_tfa_region",
    "employer_federal_unemployment_tax_rate",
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
    "in_oc",
    "in_riv",
    "in_san_francisco",
    "in_sbd",
    "in_scc",
    "in_smc",
    "in_wilmington",
    "in_yonkers",
    "is_in_snap_abawd_waived_area",
    "is_snap_abawd_hr1_in_effect",
    "is_snap_abawd_in_good_faith_exemption_window",
    "ks_dcf_csfp_county_eligible",
    "ks_tanf_county_group",
    "lcbp_age_0",
    "ma_dese_csfp_county_eligible",
    "md_applicable_local_tax_rate",
    "medicaid_ssi_recipient_state_classification",
    "pa_ccw_stepparent_county_group",
    "pa_tanf_county_group",
    "per_capita_chip",
    "per_capita_chip_gross",
    "pha_payment_standard",
    "school_meal_paid_daily_subsidy",
    "slcsp_age_0",
    "slcsp_rating_area",
    "slcsp_rating_area_default",
    "slcsp_rating_area_la_county",
    "snap_region",
    "snap_region_str",
    "snap_state_using_standard_utility_allowance",
    "snap_utility_region",
    "snap_utility_region_str",
    "state_has_universal_free_school_meals",
    "taxsim_state",
    "va_ccsp_locality_group",
    "va_medicaid_lifc_locality_group",
    "zip_code_payment_standard",
)


@pytest.fixture(scope="module")
def location_input_move():
    people = one_person_households([40])
    clean = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    clean_values = {}
    stale = {}
    for name in LOCATION_INPUTS:
        variable = clean.tax_benefit_system.get_variable(name, check_existence=True)
        period = "2024-01" if variable.definition_period == periods.MONTH else YEAR
        expected = clean.calculate(name, period).tolist()
        clean_values[name] = period, expected
        first = expected[0]
        if variable.value_type is bool:
            stale_value = not first
        elif variable.value_type is str:
            stale_value = "stale geography"
        elif variable.value_type in (int, float):
            stale_value = 999 if first != 999 else 998
        else:
            stale_value = next(
                member.name
                for member in variable.possible_values
                if member.name != first
            )
        stale[f"{name}__{period}"] = stale_value
    moved = pe.us.flat_file_microsimulation(
        people.assign(**stale, state_fips=6), year=YEAR, state="MS"
    )
    return moved, clean_values


@pytest.mark.parametrize("name", LOCATION_INPUTS)
def test_stored_location_inputs_match_a_clean_run(name, location_input_move):
    moved, clean_values = location_input_move
    period, expected = clean_values[name]
    assert moved.calculate(name, period).tolist() == expected


def test_state_assignment_preserves_oregon_provider_area_for_reimbursement():
    people = one_person_households([30, 0]).assign(
        household_id=0,
        tax_unit_id=0,
        spm_unit_id=0,
        family_id=0,
        state_fips=US_STATE_FIPS["OR"],
        weekly_hours_worked_before_lsr=[30, 0],
        **{
            "or_erdc_provider_area__2024-06": "AREA_A",
            "or_erdc_provider_type__2024-06": "STANDARD_FAMILY",
        },
    )
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="OR", spm=NATIONAL_SPM
    )
    rates = sim.calculate("or_erdc_maximum_monthly_rate", "2024-06")
    # The caretaker's 30 work hours authorize 40 weekly hours. With travel,
    # 40 * 1.25 * 4.3 = 215 monthly hours meets the 158-hour full-time threshold.
    # The June 2024 Area A standard family infant rate is $1,041.
    assert rates.tolist() == [0, 1_041]


@pytest.mark.parametrize(
    "name, period, value",
    [
        ("il_ccap_county_group", "2024-06", "GROUP_1A"),
        ("ks_ccap_rate_group", "2024", "GROUP_1"),
        ("or_erdc_provider_area", "2024-06", "AREA_A"),
        ("sd_cca_region", "2024-06", "URBAN"),
        ("wa_wccc_center_region", "2024-06", "REGION_3"),
    ],
)
def test_assignment_retains_supplied_provider_geography(name, period, value):
    column = f"{name}__{period}"
    prepared = prepare_flat_file(
        survey().assign(**{column: value}), year=YEAR, state="MS"
    )
    assert prepared[column].eq(value).all()


@pytest.fixture(scope="module")
def provider_system():
    return CountryTaxBenefitSystem()


@pytest.mark.parametrize(
    "state, name, period, value, fallback",
    [
        ("IL", "il_ccap_county_group", "2024-06", "GROUP_1A", "GROUP_2"),
        ("KS", "ks_ccap_rate_group", "2024", "GROUP_1", "GROUP_3"),
        ("OR", "or_erdc_provider_area", "2024-06", "AREA_A", "AREA_C"),
        ("SD", "sd_cca_region", "2024-06", "URBAN", "RURAL"),
        ("WA", "wa_wccc_center_region", "2024-06", "REGION_3", "REGION_1"),
    ],
    ids=["Illinois", "Kansas", "Oregon", "South Dakota", "Washington"],
)
def test_explicit_system_retains_provider_geography(
    state, name, period, value, fallback, provider_system
):
    people = in_state(one_person_households([5]))
    options = {"year": YEAR, "state": state, "tax_benefit_system": provider_system}
    residence_only = pe.us.flat_file_microsimulation(people, **options)
    with_provider = pe.us.flat_file_microsimulation(
        people.assign(**{f"{name}__{period}": value}), **options
    )

    assert residence_only.calculate(name, period).tolist() == [fallback]
    assert with_provider.calculate(name, period).tolist() == [value]


@pytest.mark.parametrize("change", ["reordered", "same_definition"])
def test_explicit_system_checks_imported_provider_enum(change, provider_system, caplog):
    # Washington's region enum is imported, so its formula globals stay the
    # bundled ones when update_variable replaces the variable's enum alone.
    # The formula returns the imported class's members, so the stored enum
    # must be that class: a copy with the same name, members and order is
    # still a different enum to the model.
    name = "wa_wccc_center_region"
    system = provider_system.clone()
    bundled = system.variables[name].possible_values
    members = list(bundled)
    if change == "reordered":
        members[3], members[4] = members[4], members[3]
    revised = ModelEnum(
        bundled.__name__, {member.name: member.value for member in members}
    )
    assert revised is not bundled
    assert (_enum_definition(revised) == _enum_definition(bundled)) == (
        change == "same_definition"
    )

    class wa_wccc_center_region(Variable):
        possible_values = revised
        default_value = revised.REGION_2
        defined_for = system.variables[name].defined_for

    system.update_variable(wa_wccc_center_region)
    assert system.variables[name].formulas

    # Index 3 is REGION_3 in the bundled enum and REGION_4 once reordered.
    people = one_person_households([5]).assign(**{f"{name}__2024-06": 3})
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="WA", tax_benefit_system=system
    )

    assert name not in sim.get_input_variables()
    assert f"unaudited formula inputs: {name}" in caplog.text


@pytest.mark.parametrize(
    "name, changed, field",
    [
        ("tax_unit_weight", "tax_unit_weight", "entity"),
        ("phone_expense", "phone_cost", "default_value"),
        ("wa_wccc_center_region", "wa_wccc_center_region", "set_input"),
        ("phone_expense", "phone_cost", "exhaustive_parameter_dependencies"),
    ],
    ids=["entity plural", "signed-zero default", "input handler", "cache dependencies"],
)
def test_override_audit_compares_loading_and_storage_fields(
    name, changed, field, provider_system, monkeypatch
):
    variables = provider_system.variables
    assert _matches_bundled_override(name, variables)
    variable = variables[changed]
    if field == "entity":
        # Same key, but a flat file's rows would be grouped by marital unit.
        regrouped = copy(variable.entity)
        regrouped.plural = "marital_units"
        value = regrouped
    elif field == "default_value":
        # Equal to the bundled 0, with a different stored float.
        assert variable.default_value == 0
        value = -0.0
    elif field == "set_input":

        def december_only(holder, period, array):
            raise NotImplementedError

        value = december_only
    else:
        value = ["gov.irs"]
    monkeypatch.setattr(variable, field, value)

    assert not _matches_bundled_override(name, variables)


def test_every_audited_override_matches_on_unchanged_systems(provider_system):
    # A mismatch would drop or refuse a bundled input as if a reform had
    # changed it. Check every audited name and audited input on a second fresh
    # registry, a clone, the exported registry, and both arms of a run whose
    # parameter reform triggers a structural reform of unaudited variables.
    names = set().union(
        *(_override_dependency_closure(name) for name in STATE_ASSIGNMENT_OVERRIDES)
    )
    assert names == set(_bundled_override_signatures())
    sim = pe.us.flat_file_microsimulation(
        one_person_households([40]),
        year=YEAR,
        state="WA",
        reform={"gov.contrib.joint_eitc.in_effect": {"2024-01-01.2100-12-31": True}},
    )
    reformed = sim.tax_benefit_system.variables["eitc_phase_out_rate"]
    assert type(reformed).__module__.endswith(".halve_joint_eitc_phase_out_rate")
    systems = {
        "fresh": provider_system,
        "clone": provider_system.clone(),
        "exported": us_system,
        "run": sim.tax_benefit_system,
        "baseline": sim.baseline.tax_benefit_system,
    }
    mismatched = [
        (label, name)
        for label, system in systems.items()
        for name in sorted(names)
        if not _matches_bundled_override(name, system.variables)
    ]
    assert mismatched == []


@pytest.mark.parametrize(
    "change", ["foreign_enum", "possible_values", "member_value", "member_index"]
)
def test_explicit_system_checks_local_provider_enum_binding(
    change, provider_system, monkeypatch, caplog
):
    name = "ks_ccap_rate_group"
    variable = provider_system.variables[name]
    enum = variable.possible_values
    if change in {"foreign_enum", "possible_values"}:
        foreign_enum = ModelEnum(
            enum.__name__,
            {member.name: member.value for member in enum},
            module=__name__,
        )
        monkeypatch.setattr(variable, "possible_values", foreign_enum)
        monkeypatch.setattr(variable, "default_value", foreign_enum.GROUP_3)
    if change == "foreign_enum":
        formula = variable.get_formula()
        monkeypatch.setitem(formula.__globals__, enum.__name__, foreign_enum)
    elif change == "member_value":
        monkeypatch.setattr(enum.GROUP_1, "_value_", "Revised Group 1")
    elif change == "member_index":
        monkeypatch.setattr(enum.GROUP_1, "index", enum.GROUP_2.index)

    people = one_person_households([5]).assign(ks_ccap_rate_group="GROUP_1")
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="KS", tax_benefit_system=provider_system
    )

    assert name not in sim.get_input_variables()
    assert f"unaudited formula inputs: {name}" in caplog.text


@pytest.mark.parametrize("on_declaring_class", [False, True])
def test_foreign_provider_enum_cannot_claim_the_declaring_module(
    provider_system, monkeypatch, caplog, on_declaring_class
):
    name = "ks_ccap_rate_group"
    variable = provider_system.variables[name]
    enum = variable.possible_values
    foreign_enum = ModelEnum(
        enum.__name__,
        {member.name: member.value for member in enum},
        module=enum.__module__,
    )

    def encode_as_default(cls, values):
        return ModelEnum.encode.__func__(
            cls, np.full(len(values), "GROUP_3", dtype=object)
        )

    monkeypatch.setattr(foreign_enum, "encode", classmethod(encode_as_default))
    monkeypatch.setattr(variable, "possible_values", foreign_enum)
    monkeypatch.setattr(variable, "default_value", foreign_enum.GROUP_3)
    formula = variable.get_formula()
    monkeypatch.setitem(formula.__globals__, enum.__name__, foreign_enum)
    if on_declaring_class:
        # The replacement then has the declaring class's source, name,
        # members and enum attribute; only its encoder differs.
        declaring_class = formula.__globals__[
            formula.__code__.co_qualname.split(".")[0]
        ]
        monkeypatch.setattr(declaring_class, "possible_values", foreign_enum)

    people = one_person_households([5]).assign(ks_ccap_rate_group="GROUP_1")
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="KS", tax_benefit_system=provider_system
    )

    assert name not in sim.get_input_variables()
    assert f"unaudited formula inputs: {name}" in caplog.text


@pytest.mark.parametrize("change", ["redirecting_encoder", "swapped_names"])
def test_lookalike_provider_enum_is_refused_on_every_binding(
    provider_system, monkeypatch, caplog, change
):
    name = "ks_ccap_rate_group"
    variable = provider_system.variables[name]
    enum = variable.possible_values
    lookalike = ModelEnum(
        enum.__name__,
        {member.name: member.value for member in enum},
        module=enum.__module__,
    )
    if change == "redirecting_encoder":
        # Exposes the bundled function as __func__ but binds another encoder.
        def encode_as_default(cls, values):
            return ModelEnum.encode.__func__(
                cls, np.full(len(values), "GROUP_3", dtype=object)
            )

        class Redirect(classmethod):
            def __get__(self, instance, owner=None):
                return classmethod(encode_as_default).__get__(instance, owner)

        monkeypatch.setattr(lookalike, "encode", Redirect(ModelEnum.encode.__func__))
    else:
        # Same keys, values and indices; decoding reads the swapped names.
        first, second = lookalike.GROUP_1, lookalike.GROUP_2
        monkeypatch.setattr(first, "_name_", "GROUP_2")
        monkeypatch.setattr(second, "_name_", "GROUP_1")
    formula = variable.get_formula()
    declaring_class = formula.__globals__[formula.__code__.co_qualname.split(".")[0]]
    monkeypatch.setattr(variable, "possible_values", lookalike)
    monkeypatch.setattr(variable, "default_value", lookalike.GROUP_3)
    monkeypatch.setitem(formula.__globals__, enum.__name__, lookalike)
    monkeypatch.setattr(declaring_class, "possible_values", lookalike)

    people = one_person_households([5]).assign(ks_ccap_rate_group="GROUP_1")
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="KS", tax_benefit_system=provider_system
    )

    assert name not in sim.get_input_variables()
    assert f"unaudited formula inputs: {name}" in caplog.text


def test_provider_enum_survives_generated_module_name_reuse(
    provider_system, monkeypatch
):
    name = "ks_ccap_rate_group"
    clone = provider_system.clone()
    variable = clone.variables[name]
    formula = variable.get_formula()
    module_name = variable.possible_values.__module__
    # Simulate Core reusing the original registry's generated module key.
    # The clone's unchanged formula still refers to its original globals.
    replacement = ModuleType(module_name)
    replacement.__dict__.update(formula.__globals__)
    monkeypatch.setitem(sys.modules, module_name, replacement)

    people = one_person_households([5]).assign(ks_ccap_rate_group="GROUP_1")
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="KS", tax_benefit_system=clone
    )

    assert name in sim.get_input_variables()
    assert sim.calculate(name, YEAR).tolist() == ["GROUP_1"]


@pytest.mark.parametrize("order", [(2023, 2024), (2024, 2023)])
def test_a_moved_file_calculates_fallback_counties_independently(order):
    sim = pe.us.flat_file_microsimulation(
        one_person_households([40]), year=YEAR, state="MS"
    )
    assert {year: sim.calculate("county", year).tolist() for year in order} == {
        2023: ["ALAMEDA_COUNTY_CA"],
        2024: ["ADAMS_COUNTY_MS"],
    }


def test_one_recorded_county_survives_calculating_the_later_year_first():
    people = in_state(one_person_households([40]), US_STATE_FIPS["VT"]).assign(
        county_fips="50007", employment_income__2025=1000
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR)
    assert sim.calculate("county", YEAR + 1).tolist() == ["CHITTENDEN_COUNTY_VT"]
    assert sim.calculate("county", YEAR).tolist() == ["CHITTENDEN_COUNTY_VT"]
    assert sim.calculate("county", YEAR - 1).tolist() == ["ALAMEDA_COUNTY_CA"]


def test_national_thresholds_do_not_depend_on_the_state():
    thresholds = [
        pe.us.flat_file_microsimulation(
            survey(), year=YEAR, state=state, spm=NATIONAL_SPM
        )
        .calculate("spm_unit_spm_threshold", YEAR)
        .values
        for state in ("CA", "MS")
    ]
    assert np.array_equal(*thresholds)


def test_a_year_before_the_file_falls_back_to_defaults():
    sim = pe.us.flat_file_microsimulation(
        survey(), year=YEAR, state="MS", spm=NATIONAL_SPM
    )
    assert set(sim.calculate("state_code", YEAR - 1).values) == {"CA"}
    assert set(sim.calculate("age", YEAR - 1).values) == {40}
    assert sim.calculate("employment_income", YEAR - 1).sum() == 0


def test_state_override_applies_to_historical_inputs():
    people = survey().rename(columns={"age": f"age__{YEAR - 1}"})
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="MS", spm=NATIONAL_SPM
    )
    assert set(sim.calculate("state_code", YEAR - 1).values) == {"MS"}


def test_a_county_keyed_rule_runs_after_a_move():
    people = survey().assign(
        county_fips=LOS_ANGELES_COUNTY, first_county_in_state="LOS_ANGELES_COUNTY_CA"
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MN")
    assert set(sim.calculate("county", YEAR).values) == {"AITKIN_COUNTY_MN"}
    sim.calculate("mn_ccap_provider_rate", f"{YEAR}-01")


def test_a_file_keeps_its_own_states():
    fips = {1: 6, 2: MISSISSIPPI, 3: 36}
    people = survey().assign(state_fips=survey()["household_id"].map(fips))
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, spm=NATIONAL_SPM)
    assert sim.calculate("state_code", YEAR).values.tolist() == ["CA", "MS", "NY"]


def test_keywords_reach_the_simulation():
    reform = {"gov.irs.credits.ctc.amount.base[0].amount": {"2024-01-01": 9000}}
    sim = pe.us.flat_file_microsimulation(
        survey(), year=YEAR, state="MS", spm=NATIONAL_SPM, reform=reform
    )
    reformed = sim.calculate("ctc", YEAR).sum()
    assert reformed > sim.baseline.calculate("ctc", YEAR).sum()


def test_a_default_system_reform_increments_the_deduction_once():
    class IncrementStandardDeduction:
        @staticmethod
        def apply(system):
            deduction = system.parameters.gov.irs.deductions.standard.amount.SINGLE
            deduction.update(period="2024", value=deduction("2024-01-01") + 1000)

    sim = pe.us.flat_file_microsimulation(
        one_person_households([30, 40]).assign(household_weight=[100, 200]),
        year=YEAR,
        state="NV",
        reform=IncrementStandardDeduction,
    )

    assert sim.calculate("standard_deduction", YEAR).tolist() == [15_600, 15_600]
    assert sim.baseline.calculate("standard_deduction", YEAR).tolist() == [
        14_600,
        14_600,
    ]
    sim.subsample(n=1, seed=1, time_period=YEAR)
    assert sim.calculate("standard_deduction", YEAR).tolist() == [15_600]
    assert sim.baseline.calculate("standard_deduction", YEAR).tolist() == [14_600]


def test_explicit_system_reform_uses_its_policy_for_both_arms_after_subsampling():
    system = CountryTaxBenefitSystem()
    deduction = system.parameters.gov.irs.deductions.standard.amount.SINGLE
    deduction.update(period="2024", value=12_000)
    people = one_person_households([30, 40]).assign(household_weight=[100, 200])
    reform = {"gov.irs.credits.ctc.amount.base[0].amount": {"2024-01-01": 9000}}
    sim = pe.us.flat_file_microsimulation(
        people,
        year=YEAR,
        state="NV",
        spm=NATIONAL_SPM,
        reform=reform,
        tax_benefit_system=system,
    )
    deduction.update(period="2024", value=13_000)

    def assert_arms(household_count):
        expected = [12_000] * household_count
        assert sim.calculate("standard_deduction", YEAR).tolist() == expected
        assert sim.baseline.calculate("standard_deduction", YEAR).tolist() == expected
        assert sim.spm_config["geography_kind"] == "national"
        assert sim.baseline.spm_config == sim.spm_config
        assert sim.calculate("spm_unit_spm_threshold", YEAR).tolist() == (
            sim.baseline.calculate("spm_unit_spm_threshold", YEAR).tolist()
        )

    assert_arms(2)
    sim.subsample(n=1, seed=1)
    assert_arms(1)


# The model uprates each pre-response input by its per-capita SOI index.
PRE_RESPONSE_INPUT_CASES = [
    (
        "employment_income",
        "employment_income_before_lsr",
        "employment_income_per_capita",
    ),
    (
        "self_employment_income",
        "self_employment_income_before_lsr",
        "self_employment_income_per_capita",
    ),
    (
        "sstb_self_employment_income",
        "sstb_self_employment_income_before_lsr",
        "self_employment_income_per_capita",
    ),
    ("weekly_hours_worked", "weekly_hours_worked_before_lsr", None),
    (
        "long_term_capital_gains",
        "long_term_capital_gains_before_response",
        "long_term_capital_gains_per_capita",
    ),
]


@pytest.mark.parametrize(("source", "canonical", "uprating"), PRE_RESPONSE_INPUT_CASES)
def test_response_inputs_match_in_both_arms_after_uprating_and_subsampling(
    source, canonical, uprating
):
    current = np.array([20, 40]) if uprating is None else np.array([20_000, 40_000])
    amounts = {2023: current / 2, 2024: current, 2026: current * 2}
    people = one_person_households([30, 40]).assign(
        household_weight=[100, 200],
        **{f"{source}__{year}": values for year, values in amounts.items()},
    )
    reform = {"gov.irs.deductions.standard.amount.SINGLE": {"2024-01-01": 1234}}
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="NV", reform=reform)
    projected = current
    if uprating is not None:
        soi = sim.tax_benefit_system.parameters.calibration.gov.irs.soi
        index = getattr(soi, uprating)
        projected = current * (index("2025-01-01") / index("2024-01-01"))
    if source == "employment_income":
        assert round(projected[0]) == 20_794

    def assert_input_parity(household_ids):
        for year, values in {2025: projected, **amounts}.items():
            for arm in (sim, sim.baseline):
                for name in (source, canonical):
                    np.testing.assert_allclose(
                        arm.calculate(name, year).values,
                        values[household_ids],
                        rtol=1e-6,
                    )

    assert_input_parity([0, 1])
    sim.subsample(n=1, seed=1, time_period=YEAR)
    assert sim.calculate("household_weight", YEAR).tolist() == [300]
    assert_input_parity(sim.calculate("household_id", YEAR).values.astype(int))


def test_input_variable_names_keep_their_first_occurrence():
    people = one_person_households([30]).assign(
        **{source: 20 for source, _, _ in PRE_RESPONSE_INPUT_CASES}
    )
    reform = {"gov.irs.deductions.standard.amount.SINGLE": {"2024-01-01": 1234}}
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="NV", reform=reform)

    # Core snapshots the baseline before US appends the pre-response names.
    baseline_names = sim.baseline.get_input_variables()
    assert {canonical for _, canonical, _ in PRE_RESPONSE_INPUT_CASES} <= set(
        baseline_names
    )
    assert sim.get_input_variables() == baseline_names


@pytest.mark.parametrize(
    ("source", "canonical"),
    [(source, canonical) for source, canonical, _ in PRE_RESPONSE_INPUT_CASES],
)
def test_identical_pre_response_inputs_coalesce_by_period(source, canonical):
    people = one_person_households([30, 40]).assign(
        **{
            source: [20, 40],
            f"{canonical}__year:{YEAR}": [20.0, 40.0],
            f"{source}__{YEAR - 1}": [10, 30],
        }
    )
    prepared = prepare_flat_file(people, year=YEAR, state="NV")
    assert not any(column.startswith(f"{source}__") for column in prepared)
    assert prepared[f"{canonical}__{YEAR}"].tolist() == [20, 40]
    assert prepared[f"{canonical}__{YEAR - 1}"].tolist() == [10, 30]


@pytest.mark.parametrize(
    ("source", "canonical"),
    [(source, canonical) for source, canonical, _ in PRE_RESPONSE_INPUT_CASES],
)
def test_conflicting_pre_response_inputs_are_refused(source, canonical):
    supplied = f"{source}__{YEAR - 1}"
    pre_response = f"{canonical}__{YEAR - 1}"
    people = one_person_households([30, 40]).assign(
        **{supplied: [20, 40], pre_response: [20, 30]}
    )
    with pytest.raises(ValueError, match=f"{supplied} and {pre_response} disagree"):
        prepare_flat_file(people, year=YEAR, state="NV")


def test_subsampling_a_flat_file_keeps_its_reform_baseline():
    # Core's subsample draws by input weight, so the file supplies one.
    people = one_person_households([30, 40]).assign(household_weight=[100, 200])
    reform = {"gov.irs.deductions.standard.amount.SINGLE": {"2024-01-01": 1234}}
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="NV", reform=reform)

    sim.subsample(n=1, seed=1)

    assert sim.get_branch("baseline") is sim.baseline
    assert sim.calculate("standard_deduction", YEAR).tolist() == [1234]
    assert sim.baseline.calculate("standard_deduction", YEAR).tolist() == [14_600]


@pytest.mark.parametrize(
    ("state", "county_fips", "county"),
    [("KS", "20091", "JOHNSON_COUNTY_KS"), ("VT", "50007", "CHITTENDEN_COUNTY_VT")],
)
def test_subsampling_keeps_geography_overridden_after_loading(
    state, county_fips, county
):
    people = one_person_households([30, 40]).assign(household_weight=[100, 200])
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="KS")
    if state != "KS":
        sim.set_input("state_fips", YEAR, np.repeat(US_STATE_FIPS[state], 2))
    sim.set_input("county_fips", YEAR, np.repeat(county_fips, 2))

    sim.subsample(n=1, seed=1)

    assert sim.calculate("state_code", YEAR).tolist() == [state]
    assert sim.calculate("county_fips", YEAR).tolist() == [county_fips]
    assert sim.calculate("county", YEAR).tolist() == [county]


@pytest.mark.parametrize("column", ["person_tax_unit_role__2024", "role"])
@pytest.mark.parametrize("role", ["member", 0])
def test_recognized_role_assignments_survive_weighted_subsampling(column, role):
    people = one_person_households([30, 40]).assign(
        household_weight=[100, 200], **{column: role}
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    assert [role.key for role in sim.populations["tax_unit"].members_role] == [
        "member",
        "member",
    ]
    sim.subsample(n=1, seed=1, time_period=YEAR)
    assert sim.calculate("household_weight", YEAR).tolist() == [300]
    assert [role.key for role in sim.populations["tax_unit"].members_role] == ["member"]


@pytest.mark.parametrize("column", ["person_tax_unit_role__2024", "role"])
@pytest.mark.parametrize("roles", [["member", "invalid"], ["member", None], [0, 1]])
def test_unrecognized_role_assignments_are_refused_in_preparation(column, roles):
    people = one_person_households([30, 40]).assign(**{column: roles})
    with pytest.raises(ValueError, match=f"{column.split('__')[0]}.*unrecognized"):
        prepare_flat_file(people, year=YEAR, state="MS")


@pytest.mark.parametrize("dtype", [object, "string"])
def test_identical_dated_role_columns_coalesce(dtype):
    roles = ["member", "member"]
    people = one_person_households([30, 40]).assign(
        person_tax_unit_role__2024=pd.Series(roles, dtype=object),
        person_tax_unit_role__2025=pd.Series(roles, dtype=dtype),
    )
    prepared = prepare_flat_file(people, year=YEAR, state="MS")
    assert prepared.filter(like="person_tax_unit_role").to_dict("list") == {
        "person_tax_unit_role__ETERNITY": roles
    }


@pytest.mark.parametrize("role_years", [(2024, 2025), (2025, 2024)])
def test_conflicting_dated_role_columns_are_refused(role_years):
    roles_by_year = {2024: ["member", "invalid"], 2025: ["invalid", "member"]}
    people = one_person_households([30, 40]).assign(
        **{f"person_tax_unit_role__{year}": roles_by_year[year] for year in role_years}
    )
    with pytest.raises(ValueError, match="person_tax_unit_role must stay the same"):
        prepare_flat_file(people, year=YEAR, state="MS")


class research_payment(Variable):
    label = "Research payment"
    value_type = float
    entity = Person
    definition_period = periods.YEAR


def _alias_territory_payment(person, period, parameters):
    state_variable = "PR"
    return person.household(state_variable, period) * 100


def _unavailable_territory_payment():
    namespace = {}
    code = compile(
        "def make_formula(state_variable):\n"
        "    def formula(person, period, parameters):\n"
        "        def read_state():\n"
        "            return person.household(state_variable, period)\n"
        "        return read_state() * 100\n"
        "    return formula\n",
        "<generated territory formula>",
        "exec",
    )
    exec(code, namespace)
    formula = namespace["make_formula"]("PR")
    with pytest.raises(OSError):
        getsource(formula)
    return formula


@pytest.mark.parametrize("source", ["alias", "unavailable"])
def test_assignment_clears_an_unaudited_custom_formula(source, caplog):
    class research_territory_payment(research_payment):
        formula = (
            _alias_territory_payment
            if source == "alias"
            else _unavailable_territory_payment()
        )

    system = CountryTaxBenefitSystem()
    system.add_variable(research_territory_payment)
    people = in_state(one_person_households([40])).assign(
        research_territory_payment=100
    )
    recorded = pe.us.flat_file_microsimulation(
        people, year=YEAR, tax_benefit_system=system
    )
    assigned = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="MS", tax_benefit_system=system
    )

    assert recorded.calculate("research_territory_payment", YEAR).tolist() == [100]
    assert assigned.calculate("research_territory_payment", YEAR).tolist() == [0]
    assert "unaudited formula inputs: research_territory_payment" in caplog.text


@pytest.mark.parametrize("explicit_system", [False, True])
def test_state_assignment_checks_replacements_of_audited_formulas(explicit_system):
    class tax_unit_household_id(Variable):
        value_type = float
        entity = TaxUnit
        label = "Tax unit household ID"
        definition_period = periods.YEAR

        def formula(tax_unit, period, parameters):
            territory = "PR"
            state = tax_unit.members.household(territory, period)
            return tax_unit.value_from_first_person(state) * 100

    people = one_person_households([40]).assign(tax_unit_household_id=100)
    options = {"year": YEAR, "state": "MS"}
    if explicit_system:
        system = CountryTaxBenefitSystem()
        system.update_variable(tax_unit_household_id)
        sim = pe.us.flat_file_microsimulation(
            people, tax_benefit_system=system, **options
        )
        assert sim.calculate("tax_unit_household_id", YEAR).tolist() == [0]
        return

    calls = []

    class ReplaceHouseholdId:
        @staticmethod
        def apply(system):
            calls.append(1)
            system.update_variable(tax_unit_household_id)

    with pytest.raises(ValueError, match="unaudited formulas.*tax_unit_household_id"):
        pe.us.flat_file_microsimulation(people, reform=ReplaceHouseholdId, **options)
    assert calls == [1]


@pytest.mark.parametrize("registry", ["singleton", "fresh"])
def test_state_assignment_refuses_unaudited_structural_formulas(registry):
    class person_id(Variable):
        value_type = int
        entity = Person
        label = "Person ID"
        definition_period = periods.YEAR

        def formula(person, period, parameters):
            return person.household("state_fips", period)

    system = us_system if registry == "singleton" else CountryTaxBenefitSystem()
    original = system.variables["person_id"]
    data_modified = system.data_modified
    people = one_person_households([40]).assign(person_id=501)
    try:
        system.update_variable(person_id)
        with pytest.raises(ValueError, match="audited structural inputs.*person_id"):
            pe.us.flat_file_microsimulation(
                people, year=YEAR, state="MS", tax_benefit_system=system
            )
    finally:
        system.variables["person_id"] = original
        system.data_modified = data_modified


@pytest.mark.parametrize(
    "income_columns, monthly_ssi",
    [
        (
            (
                "social_security_retirement",
                "pension_income",
                "interest_income",
                "dividend_income",
                "retirement_distributions",
            ),
            # SSI leaves out interest and dividends. It pays the 2024 federal
            # rate less the other $800 a month, after a $20 exclusion.
            943 - (800 - 20),
        ),
        (
            (
                "tax_exempt_pension_income",
                "taxable_pension_income",
                "ordinary_dividend_income",
                "tax_exempt_retirement_distributions",
                "taxable_retirement_distributions",
            ),
            0,
        ),
    ],
    ids=["reported-totals", "reported-subtotals"],
)
def test_assigned_snap_reads_reported_unearned_income_totals(
    income_columns, monthly_ssi
):
    # Age 70 is exempt from SNAP work rules. A working-age adult without
    # dependents and without work hours fails the ABAWD time limit in
    # Mississippi, and the model then prorates their income to zero.
    people = in_state(one_person_households([70])).assign(
        **{name: 1_200 * index for index, name in enumerate(income_columns, 1)}
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")

    # SNAP counts SSI as unearned income too.
    assert sim.calculate("snap_unearned_income", f"{YEAR}-01").tolist() == [
        1_500 + monthly_ssi
    ]


@pytest.mark.parametrize("benefit", sorted(STATE_ASSIGNMENT_REPORTED_BENEFITS))
def test_state_assignment_keeps_supplied_social_security_benefits(benefit, caplog):
    # The model stores the supplied benefit as its reported amount and
    # recalculates the benefit from it in the assigned state.
    people = in_state(one_person_households([70])).assign(**{benefit: 12_000})
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")

    assert sim.calculate(benefit, YEAR).tolist() == [12_000]
    assert sim.calculate("social_security", YEAR).tolist() == [12_000]
    assert "ignores supplied" not in caplog.text


def test_state_assignment_ignores_a_supplied_social_security_total(caplog):
    # The total adds up benefits whose formulas apply benefit policy, which can
    # read income and the state's poverty guideline. Supply the benefits.
    people = in_state(one_person_households([70])).assign(social_security=12_000)
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")

    assert "social_security" not in sim.get_input_variables()
    assert "unaudited formula inputs: social_security." in caplog.text


def test_state_assignment_refuses_benefits_a_system_would_not_route(
    provider_system, monkeypatch
):
    monkeypatch.setattr(provider_system, "_social_security_input_compatibility", False)
    people = in_state(one_person_households([70])).assign(
        social_security_retirement=12_000
    )
    with pytest.raises(ValueError, match="unaudited formulas.*social_security_ret"):
        pe.us.flat_file_microsimulation(
            people, year=YEAR, state="MS", tax_benefit_system=provider_system
        )


@pytest.mark.parametrize("change", ["total", "subtotal", "pure_component"])
def test_state_assignment_refuses_reformed_observed_income_definitions(change):
    class pension_income(Variable):
        adds = ["taxable_pension_income"]

    class tax_exempt_pension_income(Variable):
        adds = ["tax_exempt_private_pension_income"]

    class tax_exempt_private_pension_income(Variable):
        def formula(person, period, parameters):
            return person.household("state_fips", period)

    replacement = {
        "total": pension_income,
        "subtotal": tax_exempt_pension_income,
        "pure_component": tax_exempt_private_pension_income,
    }[change]

    class ChangePensionDefinition:
        @staticmethod
        def apply(system):
            system.update_variable(replacement)

    people = one_person_households([40]).assign(pension_income=1_200)
    with pytest.raises(ValueError, match="unaudited formulas.*pension_income"):
        pe.us.flat_file_microsimulation(
            people, year=YEAR, state="MS", reform=ChangePensionDefinition
        )


def _register_abolition_flag(system, name):
    from policyengine_core.parameters import Parameter

    abolitions = system.parameters.gov.abolitions
    # Core registers flags for formula-backed numeric variables. A custom
    # policy can register flags for pure inputs and Core reads those too.
    if name not in abolitions.children:
        abolitions.add_child(
            name, Parameter(name=f"gov.abolitions.{name}", data={"0000-01-01": False})
        )


def _disable_policy_variable(name, route):
    if route == "neutralize":

        class Neutralize:
            @staticmethod
            def apply(system):
                system.neutralize_variable(name)

        return Neutralize

    class RegisterAbolition:
        @staticmethod
        def apply(system):
            _register_abolition_flag(system, name)

    return (
        RegisterAbolition,
        {f"gov.abolitions.{name}": {"2024-01-01": True}},
    )


@pytest.mark.parametrize("state", ["MS", None], ids=["assigned", "recorded"])
@pytest.mark.parametrize(
    "route, reason", [("neutralize", "neutralized"), ("abolish", "abolished")]
)
def test_flat_file_refuses_disabled_state_fips(state, route, reason):
    people = one_person_households([40])
    if state is None:
        people = in_state(people, MISSISSIPPI)
    with pytest.raises(ValueError, match=rf"run's policy.*state_fips is {reason}"):
        pe.us.flat_file_microsimulation(
            people,
            year=YEAR,
            state=state,
            reform=_disable_policy_variable("state_fips", route),
        )


def test_flat_file_refuses_future_state_fips_abolition_in_baseline_only():
    system = CountryTaxBenefitSystem()
    _register_abolition_flag(system, "state_fips")
    system.parameters.gov.abolitions.state_fips.update(period="2035-01", value=True)
    reform = {"gov.abolitions.state_fips": {"ETERNITY": False}}

    with pytest.raises(ValueError, match="baseline policy.*state_fips is abolished"):
        pe.us.flat_file_microsimulation(
            one_person_households([40]),
            year=YEAR,
            state="MS",
            tax_benefit_system=system,
            reform=reform,
        )


def test_flat_file_refuses_disabled_geography_and_structure():
    names = (
        "person_id",
        *GROUP_COLUMNS,
        *(f"person_{column}" for column in GROUP_COLUMNS),
        "county_fips",
        "employment_income_before_lsr",
        "is_household_head",
        "state_code",
        "state_code_str",
        "state_name",
        "tax_unit_household_id",
    )

    class NeutralizeStructure:
        @staticmethod
        def apply(system):
            for name in names:
                system.neutralize_variable(name)

    people = in_state(one_person_households([40, 70])).assign(
        county_fips=LOS_ANGELES_COUNTY,
        employment_income=20_000,
        is_household_head=True,
        tax_unit_household_id=[0, 1],
    )
    with pytest.raises(ValueError, match="run's policy") as error:
        pe.us.flat_file_microsimulation(people, year=YEAR, reform=NeutralizeStructure)
    for name in names:
        assert re.search(rf"\b{name} is neutralized\b", str(error.value))


def test_flat_file_refuses_state_fips_disabled_by_constructor_reform(monkeypatch):
    import policyengine_us.system as country_system

    neutralize = _disable_policy_variable("state_fips", "neutralize")
    monkeypatch.setattr(
        country_system,
        "create_structural_reforms_from_parameters",
        lambda parameters, instant: neutralize,
    )

    with pytest.raises(ValueError, match="run's policy.*state_fips is neutralized"):
        pe.us.flat_file_microsimulation(
            one_person_households([40]), year=YEAR, state="MS"
        )


@pytest.mark.parametrize("route", ["neutralize", "abolish"])
@pytest.mark.parametrize(
    "supplied, disabled",
    [
        ("pension_income", "pension_income"),
        ("pension_income", "tax_exempt_pension_income"),
        ("pension_income", "tax_exempt_private_pension_income"),
        ("tax_exempt_pension_income", "tax_exempt_private_pension_income"),
    ],
    ids=["total", "subtotal", "pure-leaf", "supplied-subtotal"],
)
def test_state_assignment_refuses_disabled_observation_dependencies(
    route, supplied, disabled
):
    people = one_person_households([70]).assign(**{supplied: 12_000})
    with pytest.raises(
        ValueError, match=rf"retained overrides.*{supplied} \({disabled} is "
    ):
        pe.us.flat_file_microsimulation(
            people,
            year=YEAR,
            state="MS",
            reform=_disable_policy_variable(disabled, route),
        )


def test_state_assignment_refuses_even_a_future_temporary_abolition():
    reform = {
        "gov.abolitions.tax_exempt_pension_income": {"2035-01-01.2035-01-31": True}
    }
    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(ValueError, match="tax_exempt_pension_income is abolished"):
        pe.us.flat_file_microsimulation(people, year=YEAR, state="MS", reform=reform)


def test_state_assignment_refuses_disabled_observations_in_the_baseline():
    system = CountryTaxBenefitSystem()
    system.parameters.gov.abolitions.tax_exempt_pension_income.update(
        start="2024-01-01", value=True
    )
    reform = {"gov.abolitions.tax_exempt_pension_income": {"ETERNITY": False}}
    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(
        ValueError, match="baseline policy.*tax_exempt_pension_income is abolished"
    ):
        pe.us.flat_file_microsimulation(
            people, year=YEAR, state="MS", tax_benefit_system=system, reform=reform
        )


@pytest.mark.parametrize("route", ["neutralize", "abolish"])
def test_state_assignment_does_not_refuse_an_unaggregated_disabled_input(route):
    name = "tax_exempt_private_pension_income"
    people = one_person_households([70]).assign(**{name: 12_000})
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="MS", reform=_disable_policy_variable(name, route)
    )
    assert sim.calculate(name, YEAR).tolist() == [0]


def test_state_assignment_refuses_changed_observation_leaf_default():
    class tax_exempt_private_pension_income(Variable):
        default_value = 12_000

    class ChangeDefault:
        @staticmethod
        def apply(system):
            system.update_variable(tax_exempt_private_pension_income)

    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(ValueError, match="unaudited formulas.*pension_income"):
        pe.us.flat_file_microsimulation(
            people, year=YEAR, state="MS", reform=ChangeDefault
        )


def test_state_assignment_refuses_changed_observation_leaf_uprating():
    # The model derives the per-capita index that uprates both tax-exempt pension
    # leaves from this national total, and refuses a reform of the index itself.
    reform = {"calibration.gov.irs.soi.tax_exempt_pension_income": {"2035-01-01": 1}}
    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(
        ValueError, match="tax_exempt_.*pension_income.*changed uprating"
    ):
        pe.us.flat_file_microsimulation(people, year=YEAR, state="MS", reform=reform)


def test_state_assignment_refuses_disabled_input_carryover_for_observations():
    class DisableCarryover:
        @staticmethod
        def apply(system):
            system.auto_carry_over_input_variables = False

    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(
        ValueError, match="pension_income.*input carry-over is disabled"
    ):
        pe.us.flat_file_microsimulation(
            people, year=YEAR, state="MS", reform=DisableCarryover
        )


def test_state_assignment_refuses_reform_that_replaces_a_total_with_a_pure_input():
    class pension_income(Variable):
        value_type = float
        entity = Person
        definition_period = periods.YEAR
        label = "Pension income"

    class ReplacePensionTotal:
        @staticmethod
        def apply(system):
            system.replace_variable(pension_income)

    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(ValueError, match="unaudited formulas.*pension_income"):
        pe.us.flat_file_microsimulation(
            people, year=YEAR, state="MS", reform=ReplacePensionTotal
        )


def test_state_assignment_checks_policy_after_parameter_structural_reform(monkeypatch):
    import policyengine_us.system as country_system

    class tax_exempt_pension_income(Variable):
        adds = ["tax_exempt_private_pension_income"]

    class ChangeSubtotal:
        @staticmethod
        def apply(system):
            system.update_variable(tax_exempt_pension_income)

    # Emulate a future parameter-triggered structural reform of an audited
    # subtotal. The trigger is absent at the default instant; it is introduced
    # by the caller's parameter reform and read after Core has built the sim.
    original = country_system.create_structural_reforms_from_parameters

    def structural_reform(parameters, instant):
        if parameters(instant).gov.irs.deductions.standard.amount.SINGLE == 12_345:
            return ChangeSubtotal
        return original(parameters, instant)

    monkeypatch.setattr(
        country_system, "create_structural_reforms_from_parameters", structural_reform
    )
    people = one_person_households([70]).assign(pension_income=12_000)
    with pytest.raises(ValueError, match="unaudited formulas.*pension_income"):
        pe.us.flat_file_microsimulation(
            people,
            year=YEAR,
            state="MS",
            reform={
                "gov.irs.deductions.standard.amount.SINGLE": {"2024-07-01": 12_345}
            },
            start_instant="2024-07-01",
        )


def test_the_loader_logs_a_column_that_only_the_reform_registers(caplog):
    class ResearchPayment:
        @staticmethod
        def apply(system):
            system.update_variable(research_payment)

    people = one_person_households([40]).assign(research_payment=1250)
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="MS", reform=ResearchPayment
    )
    assert "research_payment" in caplog.text
    assert sim.calculate("research_payment", YEAR).tolist() == [0]


def test_the_loader_accepts_a_variable_registered_on_an_explicit_system(caplog):
    system = CountryTaxBenefitSystem()
    system.add_variable(research_payment)
    people = one_person_households([40]).assign(research_payment=1250)
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="MS", tax_benefit_system=system
    )
    assert "research_payment" not in caplog.text
    assert sim.calculate("research_payment", YEAR).tolist() == [1250]


def test_a_dataset_is_refused():
    with pytest.raises(ValueError, match="people"):
        pe.us.flat_file_microsimulation(survey(), year=YEAR, dataset="other.h5")


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.permutations(range(7)))
def test_memberships_follow_first_household_appearance(order):
    people = in_state(survey()).assign(
        state_fips=survey()["household_id"].map({1: 6, 2: 28, 3: 36})
    )
    shuffled = people.iloc[list(order)].reset_index(drop=True)
    prepared = prepare_flat_file(shuffled, year=YEAR)
    memberships = prepared[f"person_household_id__{YEAR}"]
    first_seen = shuffled["household_id"].drop_duplicates().tolist()
    assert [first_seen[index] for index in memberships] == (
        shuffled["household_id"].tolist()
    )


@pytest.mark.parametrize(
    ("enrollment", "exempt"),
    [
        ("is_tanf_enrolled", True),
        ("receives_tanf", True),
        (None, False),
    ],
    ids=["reported-enrollment", "reported-receipt-control", "no-enrollment-control"],
)
def test_assigned_snap_work_exemption_reads_reported_tanf_enrollment(
    enrollment, exempt
):
    month = f"{YEAR}-01"
    people = one_person_households([30]).assign(
        **{f"is_complying_with_tanf_work_requirements__{month}": True}
    )
    if enrollment is not None:
        people[f"{enrollment}__{month}"] = True
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")

    assert sim.calculate("is_tanf_enrolled", month).tolist() == [exempt]
    assert sim.calculate(
        "is_snap_work_registration_exempt_non_age", month
    ).tolist() == [exempt]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("able_contributions", 1234),
        ("public_pension_income", 1234),
        ("person_weight", 1234),
        ("ne_dhhs_has_special_needs", True),
    ],
)
def test_assigned_state_retains_fixed_observations(name, value):
    people = one_person_households([40]).assign(**{name: value})
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="NE")
    assert sim.calculate(name, YEAR).tolist() == [value]


def test_subsampling_conserves_reported_person_weight_separately():
    people = one_person_households([30, 40]).assign(household_weight=[100, 200])
    control = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    sim = pe.us.flat_file_microsimulation(
        people.assign(person_weight=[400, 500]), year=YEAR, state="MS"
    )
    assert control.calculate("person_weight", YEAR).tolist() == [100, 200]
    assert sim.calculate("person_weight", YEAR).tolist() == [400, 500]

    for arm in (sim, control):
        arm.subsample(n=1, seed=1, time_period=YEAR)
        assert arm.calculate("household_weight", YEAR).tolist() == [300]
    assert (
        sim.calculate("household_id", YEAR).tolist()
        == control.calculate("household_id", YEAR).tolist()
    )
    # Core resamples each supplied weight column independently while the
    # formula-backed default follows the resampled household weights.
    assert sim.calculate("person_weight", YEAR).tolist() == [900]
    assert control.calculate("person_weight", YEAR).tolist() == [300]


@pytest.mark.parametrize("name", ["person_weight", "spm_unit_weight"])
def test_unquantized_subsample_needs_nonzero_retained_weight(name):
    people = one_person_households([30, 40]).assign(
        household_weight=[100, 0], **{name: [0, 500]}
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")

    with pytest.raises(
        ValueError, match=rf"Cannot preserve {name}__{YEAR} total:.*zero weight"
    ):
        sim.subsample(n=1, seed=1, time_period=YEAR, quantize_weights=False)
