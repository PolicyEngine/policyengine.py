"""Unit tests for engine-agnostic geography resolution in policyengine.py."""

from __future__ import annotations

import pytest

from policyengine.geography import (
    GeographyConflictError,
    resolve_geography,
    resolve_household_geography,
)


def test_resolve_geography_us_and_uk():
    us = resolve_geography("us", {"zip_code": "75201"})
    assert us.anchor_name == "block_geoid"
    assert us.attributes["state_code"] == "TX"
    assert us.attributes["county_fips"] == "48113"
    assert us.attributes["zcta"] == "75201"
    assert len(us.attributes["school_district"]) == 7

    uk = resolve_geography("uk", {"postcode": "SW1A 1AA"})
    assert uk.anchor_name == "oa_code"
    assert uk.attributes["country"] == "ENGLAND"
    assert uk.attributes["region"] == "LONDON"
    assert uk.attributes["local_authority"] == "WESTMINSTER"
    assert uk.attributes["brma"] == "CENTRAL_LONDON"


def test_resolve_household_geography_normalizes_and_preserves_other_fields():
    norm_us, res_us = resolve_household_geography(
        "us",
        {"state_code": "NY", "in_nyc": True, "rent": 24_000},
    )
    assert norm_us["block_geoid"] == res_us.anchor
    assert norm_us["rent"] == 24_000
    assert "state_code" not in norm_us
    assert "in_nyc" not in norm_us

    norm_uk, res_uk = resolve_household_geography(
        "uk",
        {"postcode": "SW1A 1AA", "rent": 18_000},
    )
    assert norm_uk["oa_code"] == res_uk.anchor
    assert norm_uk["rent"] == 18_000
    assert "postcode" not in norm_uk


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
