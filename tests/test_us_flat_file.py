"""A researcher's flat file runs through the pinned US model, state by state."""

import logging

import numpy as np
import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytest.importorskip("policyengine_us")

from policyengine_core import periods  # noqa: E402
from policyengine_core.data import Dataset  # noqa: E402
from policyengine_core.model_api import Variable  # noqa: E402
from policyengine_us import Microsimulation  # noqa: E402
from policyengine_us.entities import Person  # noqa: E402
from policyengine_us.system import CountryTaxBenefitSystem  # noqa: E402
from policyengine_us.variables.gov.states.ks.dcf.ccap.ks_ccap_provider_type import (  # noqa: E402
    KSCCAPProviderType,
)

import policyengine as pe  # noqa: E402
from policyengine.countries.us.data import US_STATE_FIPS  # noqa: E402
from policyengine.tax_benefit_models.us.flat_file import (  # noqa: E402
    DERIVED_FROM_STATE,
    LOCAL_GEOGRAPHY,
    STATE_LABELS,
    _county_text,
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
        stale = {f"{name}__{YEAR}": "x" for name in sorted(DERIVED_FROM_STATE)}
        prepared = prepare_flat_file(
            in_state(survey()).assign(**stale), year=YEAR, state=state
        )
        for name in DERIVED_FROM_STATE:
            assert f"{name}__{YEAR}" not in prepared.columns
        assert "state-derived" in caplog.text
        assert "snap_state_using_standard_utility_allowance" in caplog.text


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


def test_a_full_year_of_months_stays_a_monthly_snap_input():
    month_span = "month:2024-01:12"
    column = f"snap__{month_span}"
    people = one_person_households([40]).assign(**{column: 120})
    prepared = pe.us.prepare_flat_file(people, year=YEAR, state="MS")
    assert column in prepared
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    assert column in sim.dataset.load()
    assert sim.get_array("snap", periods.period(month_span)).tolist() == [120]
    assert sim.get_array("snap", periods.period("2024-01")) is None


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
    assert sim.calculate("medicaid_has_known_claiming_tax_unit", YEAR - 1).tolist() == [
        False,
        True,
    ]
    expected = direct.calculate("medicaid_household_size", YEAR - 1).tolist()
    assert expected == [2, 2]
    assert sim.calculate("medicaid_household_size", YEAR - 1).tolist() == expected


@pytest.mark.parametrize("zip_codes", [[77002, 77002.0], [77002.0, 77002]])
def test_mixed_numeric_zips_give_the_same_hud_amount_in_either_order(zip_codes):
    people = in_state(one_person_households([30, 40]), US_STATE_FIPS["TX"]).assign(
        household_id=1, bedrooms=2, zip_code=pd.Series(zip_codes, dtype=object)
    )
    sim = pe.us.flat_file_microsimulation(people, year=2025)
    assert sim.calculate("zip_code", 2025).tolist() == ["77002"]
    assert sim.calculate("zip_code_payment_standard", 2025).tolist() == [19_536]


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
    people = one_person_households([40]).assign(
        eitc=100, md_local_income_tax_before_credits=1000
    )
    clean = pe.us.flat_file_microsimulation(people, year=YEAR, state="MD")
    stale = in_state(people, US_STATE_FIPS["MD"]).assign(
        county_fips="24510", md_applicable_local_tax_rate=0.032
    )
    moved = pe.us.flat_file_microsimulation(stale, year=YEAR, state="MD")
    expected = clean.calculate("md_local_eitc", YEAR).tolist()
    assert expected == pytest.approx([30.30])
    assert moved.calculate("md_local_eitc", YEAR).tolist() == expected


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
    "pha_payment_standard",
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
    people = one_person_households([0]).assign(
        state_fips=US_STATE_FIPS["OR"],
        **{
            "or_erdc_provider_area__2024-06": "AREA_A",
            "or_erdc_provider_type__2024-06": "STANDARD_FAMILY",
            "or_erdc_monthly_care_hours__2024-06": 158,
        },
    )
    sim = pe.us.flat_file_microsimulation(
        people, year=YEAR, state="OR", spm=NATIONAL_SPM
    )
    assert sim.calculate("or_erdc_maximum_monthly_rate", "2024-06").tolist() == [1041]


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
def test_the_loader_reads_role_columns(column):
    people = one_person_households([30, 40]).assign(**{column: ["member", "invalid"]})
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    roles = sim.populations["tax_unit"].members_role
    assert [getattr(role, "key", None) for role in roles] == ["member", None]


@pytest.mark.parametrize(
    ("role_years", "expected"),
    [((2024, 2025), ["member", None]), ((2025, 2024), [None, "member"])],
)
def test_the_loader_uses_the_first_dated_role_column(role_years, expected):
    roles_by_year = {2024: ["member", "invalid"], 2025: ["invalid", "member"]}
    people = one_person_households([30, 40]).assign(
        **{f"person_tax_unit_role__{year}": roles_by_year[year] for year in role_years}
    )
    sim = pe.us.flat_file_microsimulation(people, year=YEAR, state="MS")
    roles = sim.populations["tax_unit"].members_role
    assert [getattr(role, "key", None) for role in roles] == expected


class research_payment(Variable):
    label = "Research payment"
    value_type = float
    entity = Person
    definition_period = periods.YEAR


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
def test_row_order_changes_no_household(order):
    """Shuffling a file's rows changes the order of results, not any household."""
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
