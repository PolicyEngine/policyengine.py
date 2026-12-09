"""Unit tests for engine-agnostic geography resolution in policyengine.py."""

from __future__ import annotations

import builtins
import os
import subprocess
import sys
import textwrap
from importlib.util import find_spec

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from policyengine.geography import (
    GeographyConflictError,
    geography_provenance_dict,
    resolve_geography,
    resolve_household_geography,
)


def test_import_policyengine_does_not_need_microcosm_geo():
    """microcosm-geo comes with the country extras, so the base package must
    import without it; the geography names load on first use."""
    script = textwrap.dedent(
        """
        import sys

        class _NoMicrocosm:
            def find_spec(self, name, path=None, target=None):
                if name == "microcosm" or name.startswith("microcosm."):
                    raise ModuleNotFoundError(f"No module named {name!r}", name=name)
                return None

        sys.meta_path.insert(0, _NoMicrocosm())
        import policyengine

        assert "policyengine.geography" not in sys.modules
        assert "microcosm" not in sys.modules
        try:
            policyengine.resolve_geography
        except ModuleNotFoundError as error:
            assert error.name == "microcosm", error.name
        else:
            raise AssertionError("resolve_geography loaded without microcosm-geo")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=os.environ.copy(),
    )
    assert result.returncode == 0, result.stderr

    import policyengine

    assert policyengine.resolve_geography is resolve_geography
    assert policyengine.GeographyConflictError is GeographyConflictError


def test_resolve_geography_us_and_uk():
    us = resolve_geography("us", {"zip_code": "75201"})
    assert us.anchor_name == "block_geoid"
    assert us.attributes["state_code"] == "TX"
    assert us.attributes["county_fips"] == "48113"
    assert us.attributes["zcta"] == "75201"
    assert len(us.attributes["school_district"]) == 7
    assert "zip_code" in us.supplied_fields
    assert "county_fips" in us.inferred_fields
    assert len(us.spine_sha256) == 64

    # Non-ZCTA HUD SAFMR ZIP preserves supplied zip_code alongside canonical block_geoid
    norm_ks, res_ks = resolve_household_geography(
        "us",
        {"state_code": "KS", "zip_code": "66036", "bedrooms": 2},
        model_supports_anchor=True,
    )
    assert res_ks is not None
    assert norm_ks["block_geoid"].startswith("20")
    assert norm_ks["zip_code"] == "66036"
    assert "state_code" not in norm_ks

    # Uppercase country codes preserve non-ZCTA ZIP identically to lowercase
    norm_ks_upper, _ = resolve_household_geography(
        "US",
        {"state_code": "KS", "zip_code": "66036", "bedrooms": 2},
        model_supports_anchor=True,
    )
    assert norm_ks_upper == norm_ks

    # Named US county & CT 2022 planning region resolve directly at wrapper boundary
    ala = resolve_geography("us", {"county": "ALAMEDA_COUNTY_CA"})
    assert ala.attributes["county_fips"] == "06001"
    ct = resolve_geography("us", {"county_fips": "09110"})
    assert ct.attributes["county_fips"] == "09003"
    assert ct.aliases_applied == {"county_fips": "09110->09003"}

    uk = resolve_geography("uk", {"local_authority": "WESTMINSTER"})
    assert uk.anchor_name == "oa_code"
    assert uk.attributes["country"] == "ENGLAND"
    assert uk.attributes["region"] == "LONDON"
    assert uk.attributes["local_authority"] == "WESTMINSTER"
    assert uk.attributes["brma"] == "CENTRAL_LONDON"

    # Abolished pre-2023 UK local authorities map to 2023 unitary successors
    carlisle = resolve_geography("uk", {"local_authority": "CARLISLE"})
    assert carlisle.attributes["local_authority"] == "CUMBERLAND"
    assert carlisle.aliases_applied == {"local_authority": "CARLISLE->CUMBERLAND"}


def test_resolve_household_geography_normalizes_and_preserves_other_fields():
    norm_us, res_us = resolve_household_geography(
        "us",
        {"state_code": "NY", "in_nyc": True, "rent": 24_000},
    )
    assert res_us is not None
    assert norm_us["block_geoid"] == res_us.anchor
    assert norm_us["rent"] == 24_000
    assert "state_code" not in norm_us
    assert "in_nyc" not in norm_us
    prov = geography_provenance_dict(res_us)
    assert prov is not None
    assert prov["state_code"] == "NY"
    assert len(prov["spine_sha256"]) == 64

    norm_uk, res_uk = resolve_household_geography(
        "uk",
        {"local_authority": "WESTMINSTER", "rent": 18_000},
    )
    assert res_uk is not None
    assert norm_uk["oa_code"] == res_uk.anchor
    assert norm_uk["rent"] == 18_000
    assert "local_authority" not in norm_uk


def test_geography_axis_skips_fixed_anchor_injection():
    norm_uk, res_uk = resolve_household_geography(
        "uk",
        {"rent": 12_000},
        axis_variables=frozenset({"region"}),
    )
    assert res_uk is None
    assert "oa_code" not in norm_uk
    assert norm_uk == {"rent": 12_000}
    assert geography_provenance_dict(res_uk) is None

    norm_us, res_us = resolve_household_geography(
        "us",
        {"rent": 12_000},
        axis_variables=frozenset({"state_code"}),
    )
    assert res_us is None
    assert "block_geoid" not in norm_us


def test_pre_spine_model_compatibility_preserves_legacy_inputs():
    norm_us, res_us = resolve_household_geography(
        "us",
        {"state_code": "CA", "county_fips": "06037", "rent": 24_000},
        model_supports_anchor=False,
    )
    assert res_us is not None
    assert res_us.attributes["county_fips"] == "06037"
    assert norm_us == {
        "state_code": "CA",
        "state_fips": 6,
        "county_fips": "06037",
        "rent": 24_000,
    }
    assert "block_geoid" not in norm_us
    prov_val_us = geography_provenance_dict(res_us, applied_to_engine=False)
    assert prov_val_us is not None
    assert prov_val_us["applied_to_engine"] is False
    assert prov_val_us["mode"] == "validation_only"

    norm_uk, res_uk = resolve_household_geography(
        "uk",
        {"region": "SCOTLAND", "rent": 12_000},
        model_supports_anchor=False,
    )
    assert res_uk is not None
    assert res_uk.attributes["region"] == "SCOTLAND"
    assert norm_uk == {"region": "SCOTLAND", "rent": 12_000}
    assert "oa_code" not in norm_uk
    prov_val_uk = geography_provenance_dict(res_uk, applied_to_engine=False)
    assert prov_val_uk is not None
    assert prov_val_uk["applied_to_engine"] is False
    assert prov_val_uk["mode"] == "validation_only"
    prov_anchor_uk = geography_provenance_dict(res_uk, applied_to_engine=True)
    assert prov_anchor_uk is not None
    assert prov_anchor_uk["applied_to_engine"] is True
    assert prov_anchor_uk["mode"] == "anchor"

    # Historical UK receipt reflects pre-reorganization authority & code for year < abolition_year
    carlisle = resolve_geography("uk", {"local_authority": "CARLISLE"})
    prov_2022 = geography_provenance_dict(carlisle, applied_to_engine=True, year=2022)
    assert prov_2022 is not None
    assert prov_2022["local_authority"] == "CARLISLE"
    assert prov_2022["local_authority_code"] == "E07000028"
    prov_2023 = geography_provenance_dict(carlisle, applied_to_engine=True, year=2023)
    assert prov_2023 is not None
    assert prov_2023["local_authority"] == "CUMBERLAND"
    assert prov_2023["local_authority_code"] == "E06000063"

    # Numeric-looking geographic string identifiers stay strings in output conversion
    from policyengine.geography import convert_household_output_value

    assert convert_household_output_value("06037") == "06037"
    assert convert_household_output_value("060371011101000") == "060371011101000"
    assert convert_household_output_value(42) == 42.0

    # Non-text integer county_fips is preserved so native US SPM rejects it as non-text
    norm_int_county, _ = resolve_household_geography(
        "us", {"county_fips": 36061}, model_supports_anchor=True
    )
    assert norm_int_county["county_fips"] == 36061
    assert isinstance(norm_int_county["county_fips"], int)
    norm_str_county, _ = resolve_household_geography(
        "us", {"county_fips": "36061"}, model_supports_anchor=True
    )
    assert "county_fips" not in norm_str_county

    # Under the OGL-only NI spine (split_oa_brmas == {}), N20000795 is natively BELFAST:
    # redundant brma='BELFAST' is stripped, while conflicting LOUGH_NEAGH_UPPER is rejected.
    norm_belfast_oa, res_belfast_oa = resolve_household_geography(
        "uk",
        {"oa_code": "N20000795", "brma": "BELFAST"},
        model_supports_anchor=True,
    )
    assert res_belfast_oa is not None
    assert res_belfast_oa.attributes["brma"] == "BELFAST"
    assert norm_belfast_oa["oa_code"] == "N20000795"
    assert "brma" not in norm_belfast_oa

    with pytest.raises(GeographyConflictError):
        resolve_household_geography(
            "uk",
            {"oa_code": "N20000795", "brma": "LOUGH_NEAGH_UPPER"},
            model_supports_anchor=True,
        )
    assert norm_str_county["block_geoid"].startswith("36061")


@pytest.mark.parametrize(
    ("country", "bad"),
    [
        ("us", {"state_code": "CA", "zip_code": "10001"}),
        ("uk", {"region": "LONDON", "local_authority": "MAIDSTONE"}),
    ],
)
def test_resolve_household_geography_raises_on_conflict(country, bad):
    with pytest.raises(GeographyConflictError):
        resolve_household_geography(country, bad)


# Property tests. Each draws constraints from one resolved place, so every
# draw is consistent with that place, or from two places that share nothing,
# so every draw is a contradiction.

_US_FIELDS = ("state_code", "state_fips", "county_fips", "zip_code")
_UK_FIELDS = ("country", "region", "local_authority", "brma", "oa_code")


def _us_place(zip_code: str) -> dict:
    """The resolved state, county and ZIP of one US ZIP code's anchor."""
    resolved = resolve_geography("us", {"zip_code": zip_code})
    return {
        "state_code": resolved.attributes["state_code"],
        "state_fips": int(resolved.attributes["state_fips"]),
        "county_fips": resolved.attributes["county_fips"],
        "zip_code": zip_code,
    }


def _uk_place(constraints: dict) -> dict:
    """The resolved country, region, authority, BRMA and OA of one UK anchor."""
    resolved = resolve_geography("uk", constraints)
    place = {key: resolved.attributes[key] for key in _UK_FIELDS if key != "oa_code"}
    place["oa_code"] = resolved.anchor
    return place


def _assert_honours(resolved, supplied: dict) -> None:
    for key, value in supplied.items():
        if key == resolved.anchor_name:
            assert resolved.anchor == value
        elif key == "zip_code":
            assert resolved.attributes["zcta"] == value
        else:
            assert resolved.attributes[key] == value, key


@settings(max_examples=40, deadline=None)
@given(
    zip_code=st.sampled_from(["75201", "10001"]),
    keys=st.sets(st.sampled_from(_US_FIELDS), min_size=1),
)
def test_any_subset_of_one_us_place_resolves_to_that_place(zip_code, keys):
    place = _us_place(zip_code)
    supplied = {key: place[key] for key in keys}

    resolved = resolve_geography("us", supplied)

    _assert_honours(resolved, supplied)
    assert resolve_geography("us", supplied).anchor == resolved.anchor
    out, from_household = resolve_household_geography(
        "us", {**supplied, "rent": 24_000}
    )
    assert from_household is not None
    assert from_household.anchor == resolved.anchor
    assert out["block_geoid"] == resolved.anchor
    assert out["rent"] == 24_000


@settings(max_examples=40, deadline=None)
@given(keys=st.sets(st.sampled_from(_UK_FIELDS), min_size=1))
def test_any_subset_of_one_uk_place_resolves_to_that_place(keys):
    place = _uk_place({"local_authority": "WESTMINSTER"})
    supplied = {key: place[key] for key in keys}

    resolved = resolve_geography("uk", supplied)

    _assert_honours(resolved, supplied)
    assert resolve_geography("uk", supplied).anchor == resolved.anchor
    out, from_household = resolve_household_geography(
        "uk", {**supplied, "rent": 18_000}
    )
    assert from_household is not None
    assert from_household.anchor == resolved.anchor
    assert out["oa_code"] == resolved.anchor
    assert out["rent"] == 18_000


@st.composite
def _split(draw, fields):
    """Two non-empty, disjoint sets of field names."""
    keys = draw(st.sets(st.sampled_from(fields), min_size=2))
    first = draw(
        st.sets(st.sampled_from(sorted(keys)), min_size=1, max_size=len(keys) - 1)
    )
    return first, keys - first


@settings(max_examples=40, deadline=None)
@given(split=_split(_US_FIELDS))
def test_fields_from_two_us_places_raise(split):
    texas, new_york = _us_place("75201"), _us_place("10001")
    from_texas, from_new_york = split
    constraints = {
        **{key: texas[key] for key in from_texas},
        **{key: new_york[key] for key in from_new_york},
    }

    with pytest.raises(GeographyConflictError):
        resolve_geography("us", constraints)
    with pytest.raises(GeographyConflictError):
        resolve_household_geography("us", {**constraints, "rent": 24_000})


@settings(max_examples=40, deadline=None)
@given(split=_split(_UK_FIELDS))
def test_fields_from_two_uk_places_raise(split):
    london = _uk_place({"local_authority": "WESTMINSTER"})
    scotland = _uk_place({"region": "SCOTLAND"})
    from_london, from_scotland = split
    constraints = {
        **{key: london[key] for key in from_london},
        **{key: scotland[key] for key in from_scotland},
    }

    with pytest.raises(GeographyConflictError):
        resolve_geography("uk", constraints)
    with pytest.raises(GeographyConflictError):
        resolve_household_geography("uk", {**constraints, "rent": 18_000})


@settings(max_examples=60, deadline=None)
@given(
    county=st.integers(min_value=1, max_value=999),
    spelling=st.sampled_from(["padded", "plain", "integer"]),
    beside=st.sampled_from(
        [{}, {"state_code": "NY"}, {"state_fips": 36}, {"zip_code": "10001"}]
    ),
    model_supports_anchor=st.booleans(),
)
def test_a_county_number_without_its_state_raises(
    county, spelling, beside, model_supports_anchor
):
    """county_fips is the 5-digit state and county code. A 1-3 digit county
    number is not completed from the state or ZIP beside it, on any model; it
    raises, naming the field."""
    county_fips = {"padded": f"{county:03d}", "plain": str(county), "integer": county}
    constraints = {**beside, "county_fips": county_fips[spelling]}

    with pytest.raises(GeographyConflictError, match="county_fips"):
        resolve_geography("us", constraints)
    with pytest.raises(GeographyConflictError, match="county_fips"):
        resolve_household_geography(
            "us",
            {**constraints, "rent": 24_000},
            model_supports_anchor=model_supports_anchor,
        )


@settings(max_examples=40, deadline=None)
@given(
    zip_code=st.sampled_from(["75201", "10001"]),
    keys=st.sets(st.sampled_from(_US_FIELDS), min_size=1),
)
def test_pre_spine_models_get_the_inputs_plus_the_resolved_state(zip_code, keys):
    """A pre-spine policyengine-us gets the caller's inputs unchanged, plus the
    resolved state code and state FIPS where the caller gave none."""
    place = _us_place(zip_code)
    supplied = {key: place[key] for key in keys}

    out, resolved = resolve_household_geography(
        "us", {**supplied, "rent": 24_000}, model_supports_anchor=False
    )

    assert resolved is not None
    expected = {**supplied, "rent": 24_000}
    if "state_fips" not in supplied:
        expected["state_fips"] = place["state_fips"]
    if not {"state_code", "state_fips"} & keys:
        expected["state_code"] = place["state_code"]
    assert out == expected


@pytest.mark.parametrize(
    ("planning_region", "legacy_county"), [("09130", "09007"), (9130, 9007)]
)
def test_pre_spine_models_get_the_legacy_county_of_a_ct_planning_region(
    planning_region, legacy_county
):
    """A pre-spine policyengine-us reads Connecticut's legacy counties, not its
    2022 planning regions, so it gets the legacy county the planning region
    resolves to, in the caller's type, plus the resolved state FIPS."""
    out, resolved = resolve_household_geography(
        "us",
        {"state_code": "CT", "county_fips": planning_region, "rent": 24_000},
        model_supports_anchor=False,
    )

    assert resolved is not None
    assert resolved.attributes["county_fips"] == "09007"
    assert resolved.aliases_applied == {"county_fips": "09130->09007"}
    assert out == {
        "state_code": "CT",
        "state_fips": 9,
        "county_fips": legacy_county,
        "rent": 24_000,
    }


_US_ENUM_KEYS = ("state_code", "state_name", "county")
_UK_ENUM_KEYS = ("region", "country", "local_authority", "brma")


@settings(max_examples=60, deadline=None)
@given(
    country_and_key=st.sampled_from(
        [("us", key) for key in _US_ENUM_KEYS] + [("uk", key) for key in _UK_ENUM_KEYS]
    ),
    ordinal=st.integers(min_value=0, max_value=10_000),
)
def test_enum_ordinals_raise_without_the_country_package(country_and_key, ordinal):
    """An enum ordinal means a member of the country package's enum. Without
    the package there is no member order to read it against, so it raises."""
    country, key = country_and_key
    real_import = builtins.__import__

    def block_country_packages(name, *args, **kwargs):
        if name.startswith(("policyengine_us", "policyengine_uk")):
            raise ImportError(f"blocked {name}")
        return real_import(name, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(builtins, "__import__", block_country_packages)
        with pytest.raises(GeographyConflictError, match=key):
            resolve_geography(country, {key: ordinal})


def _us_enum_names() -> dict[str, list[str]]:
    from policyengine_us.variables.household.demographic.geographic.state_code import (
        StateCode,
    )
    from policyengine_us.variables.household.demographic.geographic.state_name import (
        StateName,
    )

    try:
        from policyengine_us.variables.household.demographic.geographic.county.county_enum import (
            County,
        )
    except ImportError:
        from policyengine_us.variables.household.demographic.geographic.county.county import (
            County,
        )
    return {
        "state_code": StateCode._member_names_,
        "state_name": StateName._member_names_,
        "county": County._member_names_,
    }


def _uk_enum_names() -> dict[str, list[str]]:
    from policyengine_uk.variables.household.demographic.country import Country
    from policyengine_uk.variables.household.demographic.geography import Region
    from policyengine_uk.variables.household.demographic.locations import (
        BRMAName,
        LocalAuthority,
    )

    return {
        "region": Region._member_names_,
        "country": Country._member_names_,
        "local_authority": LocalAuthority._member_names_,
        "brma": BRMAName._member_names_,
    }


_COMPARED_ATTRIBUTES = {
    "us": ("state_code", "county_fips"),
    "uk": ("country", "region", "local_authority", "brma"),
}


def _outcome(country: str, constraints: dict):
    try:
        resolved = resolve_geography(country, constraints)
    except GeographyConflictError:
        return "conflict"
    return resolved.anchor, [
        resolved.attributes.get(key) for key in _COMPARED_ATTRIBUTES[country]
    ]


def _assert_ordinal_reads_as_member_name(country, names_by_key, data):
    key = data.draw(st.sampled_from(sorted(names_by_key)), label="key")
    names = names_by_key[key]
    ordinal = data.draw(
        st.sampled_from(
            [index for index, name in enumerate(names) if name != "UNKNOWN"]
        ),
        label="ordinal",
    )
    assert _outcome(country, {key: ordinal}) == _outcome(country, {key: names[ordinal]})


@pytest.mark.skipif(
    find_spec("policyengine_us") is None, reason="needs policyengine-us"
)
@settings(max_examples=60, deadline=None)
@given(data=st.data())
def test_us_enum_ordinal_resolves_as_the_installed_member_name(data):
    _assert_ordinal_reads_as_member_name("us", _us_enum_names(), data)


@pytest.mark.skipif(
    find_spec("policyengine_uk") is None, reason="needs policyengine-uk"
)
@settings(max_examples=60, deadline=None)
@given(data=st.data())
def test_uk_enum_ordinal_resolves_as_the_installed_member_name(data):
    _assert_ordinal_reads_as_member_name("uk", _uk_enum_names(), data)


@pytest.mark.skipif(
    find_spec("policyengine_us") is None, reason="needs policyengine-us"
)
def test_us_enum_ordinals_are_member_indices_not_fips_codes():
    # state_code=42 is the 43rd StateCode member (TX, FIPS 48); state_fips=42 is PA.
    assert resolve_geography("us", {"state_code": 42}).attributes["state_fips"] == 48
    assert resolve_geography("us", {"state_fips": 42}).attributes["state_code"] == "PA"
    # county=1001 is a County member (Breathitt County, KY), not FIPS 01001.
    assert resolve_geography("us", {"county": 1001}).attributes["county_fips"] == (
        "21025"
    )
