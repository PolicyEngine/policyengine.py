"""Unit tests for engine-agnostic geography resolution in policyengine.py."""

from __future__ import annotations

import pytest

from policyengine.geography import (
    GeographyConflictError,
    geography_provenance_dict,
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


def test_us_integer_county_enum_matches_policyengine_us():
    pytest.importorskip("policyengine_us")
    # Native policyengine-us county=1001 is enum index 1001 (Breathitt County, KY 21025),
    # NOT FIPS 01001 (Autauga County, AL).
    norm_ky, res_ky = resolve_household_geography("us", {"county": 1001})
    assert res_ky is not None
    assert res_ky.attributes["county_fips"] == "21025"
    assert res_ky.attributes["state_code"] == "KY"
    assert norm_ky["block_geoid"].startswith("21025")

    norm_pair, res_pair = resolve_household_geography(
        "us", {"state_code": "KY", "county": 1001}
    )
    assert res_pair is not None
    assert res_pair.attributes["county_fips"] == "21025"
    assert norm_pair["block_geoid"].startswith("21025")

    # Public resolve_geography matches resolve_household_geography identically
    pub_ky = resolve_geography("us", {"county": 1001})
    assert pub_ky.attributes["county_fips"] == "21025"
    assert pub_ky.attributes["state_code"] == "KY"
    pub_pair = resolve_geography("us", {"state_code": "KY", "county": 1001})
    assert pub_pair.attributes["county_fips"] == "21025"

    # StateCode.TX.index == 42 decodes as TX (FIPS 48), while state_fips=42 remains PA.
    norm_tx, res_tx = resolve_household_geography("us", {"state_code": 42})
    assert res_tx is not None
    assert res_tx.attributes["state_code"] == "TX"
    assert res_tx.attributes["state_fips"] == 48
    assert norm_tx["block_geoid"].startswith("48")

    _, res_pa = resolve_household_geography("us", {"state_fips": 42})
    assert res_pa is not None
    assert res_pa.attributes["state_code"] == "PA"
    assert res_pa.attributes["state_fips"] == 42


def test_uk_integer_enum_indices_match_policyengine_uk():
    pytest.importorskip("policyengine_uk")
    # Region.SCOTLAND.index == 11; BRMAName.BELFAST.index == 152.
    norm_scot, res_scot = resolve_household_geography("uk", {"region": 11})
    assert res_scot is not None
    assert res_scot.attributes["region"] == "SCOTLAND"
    assert norm_scot["oa_code"].startswith("S")

    norm_belfast, res_belfast = resolve_household_geography(
        "uk", {"oa_code": "N20000795", "brma": 152}
    )
    assert res_belfast is not None
    assert res_belfast.attributes["brma"] == "BELFAST"
    assert norm_belfast["oa_code"] == "N20000795"
    assert "brma" not in norm_belfast

    _, res_belfast_ord = resolve_household_geography("uk", {"brma": 152})
    assert res_belfast_ord is not None
    assert res_belfast_ord.attributes["brma"] == "BELFAST"

    pub_scot = resolve_geography("uk", {"region": 11})
    assert pub_scot.attributes["region"] == "SCOTLAND"


def test_enum_decoding_consistent_without_optional_country_models(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def _block_country_models(name, *args, **kwargs):
        if name.startswith(("policyengine_us", "policyengine_uk")):
            raise ImportError(f"blocked {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_country_models)

    res_tx = resolve_geography("us", {"state_code": 42})
    assert res_tx.attributes["state_code"] == "TX"
    assert res_tx.attributes["state_fips"] == 48

    res_pa = resolve_geography("us", {"state_fips": 42})
    assert res_pa.attributes["state_code"] == "PA"
    assert res_pa.attributes["state_fips"] == 42

    res_scot = resolve_geography("uk", {"region": 11})
    assert res_scot.attributes["region"] == "SCOTLAND"

    with pytest.raises(GeographyConflictError):
        resolve_geography("us", {"county": 1001})
    with pytest.raises(GeographyConflictError):
        resolve_geography("uk", {"brma": 152})


def test_us_dataset_loader_is_column_order_independent():
    pytest.importorskip("policyengine_us")
    pytest.importorskip("policyengine_us.tools.geography.block_resolver")
    from types import SimpleNamespace

    import pandas as pd
    from policyengine_us import Microsimulation

    from policyengine.tax_benefit_models.us.model import us_latest

    class _EmptyMicrosimulation(Microsimulation):
        default_dataset = None

    for order in (["block_geoid", "state_code"], ["state_code", "block_geoid"]):
        hh_cols = {"household_id": [1], "household_weight": [1.0]}
        for col in order:
            hh_cols[col] = ["481130005021008"] if col == "block_geoid" else ["NY"]
        person = pd.DataFrame(
            {
                "person_id": [1],
                "age": [35.0],
                "employment_income": [60_000.0],
                "person_household_id": [1],
                "person_spm_unit_id": [1],
                "person_family_id": [1],
                "person_tax_unit_id": [1],
                "person_marital_unit_id": [1],
            }
        )
        tables = {
            "person": person,
            "household": pd.DataFrame(hh_cols),
            "spm_unit": pd.DataFrame({"spm_unit_id": [1]}),
            "family": pd.DataFrame({"family_id": [1]}),
            "tax_unit": pd.DataFrame({"tax_unit_id": [1]}),
            "marital_unit": pd.DataFrame({"marital_unit_id": [1]}),
        }
        ds = SimpleNamespace(
            year=2026,
            data=SimpleNamespace(entity_data=tables, **tables),
        )
        sim = _EmptyMicrosimulation(situation={}, default_input_period=2026)
        us_latest._build_simulation_from_dataset(sim, ds, sim.tax_benefit_system)
        assert sim.calculate("state_code_str", 2026).tolist() == ["TX"]
        assert float(sim.calculate("state_income_tax", 2026)[0]) == pytest.approx(0.0)


def test_us_dataset_loader_mixed_rows_stay_in_dataset_mode():
    """Round 38 #9: reconcile_dataset_geography runs while _loading_dataset=True."""
    pytest.importorskip("policyengine_us")
    pytest.importorskip("policyengine_us.tools.geography.block_resolver")
    from types import SimpleNamespace

    import pandas as pd
    from policyengine_us import Microsimulation

    from policyengine.tax_benefit_models.us.model import us_latest

    class _EmptyMicrosimulation(Microsimulation):
        default_dataset = None

    def _run_mixed(hh_cols: dict) -> Microsimulation:
        n = len(next(iter(hh_cols.values())))
        ids = list(range(1, n + 1))
        person = pd.DataFrame(
            {
                "person_id": ids,
                "age": [35.0] * n,
                "employment_income": [60_000.0] * n,
                "person_household_id": ids,
                "person_spm_unit_id": ids,
                "person_family_id": ids,
                "person_tax_unit_id": ids,
                "person_marital_unit_id": ids,
            }
        )
        tables = {
            "person": person,
            "household": pd.DataFrame(
                {"household_id": ids, "household_weight": [1.0] * n, **hh_cols}
            ),
            "spm_unit": pd.DataFrame({"spm_unit_id": ids}),
            "family": pd.DataFrame({"family_id": ids}),
            "tax_unit": pd.DataFrame({"tax_unit_id": ids}),
            "marital_unit": pd.DataFrame({"marital_unit_id": ids}),
        }
        ds = SimpleNamespace(
            year=2026,
            data=SimpleNamespace(entity_data=tables, **tables),
        )
        sim = _EmptyMicrosimulation(situation={}, default_input_period=2026)
        us_latest._build_simulation_from_dataset(sim, ds, sim.tax_benefit_system)
        return sim

    # Mixed Dallas anchored block + unanchored NYC row preserves NYC ($1,715.49)
    sim_nyc = _run_mixed(
        {
            "block_geoid": ["481130005021008", ""],
            "state_fips": [48, 36],
            "county_fips": ["48113", "36061"],
        }
    )
    assert sim_nyc.calculate("state_code_str", 2026).tolist() == ["TX", "NY"]
    assert float(sim_nyc.calculate("nyc_income_tax", 2026)[1]) == pytest.approx(
        1_715.49, abs=5.0
    )

    # Mixed Dallas anchored block + unanchored Armed Forces (AE, state_fips=0) succeeds
    sim_ae = _run_mixed(
        {
            "block_geoid": ["481130005021008", ""],
            "state_code_str": ["TX", "AE"],
            "state_fips": [48, 0],
        }
    )
    assert sim_ae.calculate("state_code_str", 2026).tolist() == ["TX", "AE"]
    assert float(sim_ae.calculate("state_income_tax", 2026)[1]) == pytest.approx(0.0)

    # Round 53 #3 & Round 54 #4: Unanchored Manhattan dataset with missing in_nyc=[None, True]
    # and nullable pandas boolean Series [pd.NA, True] both load cleanly and derive [True, True].
    sim_null_nyc = _run_mixed(
        {
            "state_code": ["NY", "NY"],
            "county_fips": ["36061", "36061"],
            "in_nyc": [None, True],
        }
    )
    assert sim_null_nyc.calculate("in_nyc", 2026).tolist() == [True, True]
    assert float(sim_null_nyc.calculate("nyc_income_tax", 2026)[0]) > 1_000.0

    sim_pdna_nyc = _run_mixed(
        {
            "state_code": ["NY", "NY"],
            "county_fips": ["36061", "36061"],
            "in_nyc": pd.Series([pd.NA, True], dtype="boolean"),
        }
    )
    assert sim_pdna_nyc.calculate("in_nyc", 2026).tolist() == [True, True]
    assert float(sim_pdna_nyc.calculate("nyc_income_tax", 2026)[0]) > 1_000.0


def test_us_dataset_loader_calls_reconcile_while_loading_dataset(monkeypatch):
    """Round 45 #12: Verify _loading_dataset=True during reconcile even on pre-spine US pins."""
    pytest.importorskip("policyengine_us")
    import sys
    import types
    from types import SimpleNamespace

    import pandas as pd
    from policyengine_us import Microsimulation

    from policyengine.tax_benefit_models.us.model import us_latest

    class _EmptyMicrosimulation(Microsimulation):
        default_dataset = None

    observed: list[tuple[bool, list[str]]] = []

    def _fake_reconcile(sim):
        observed.append(
            (bool(getattr(sim, "_loading_dataset", False)), list(sim.input_variables))
        )

    try:
        import policyengine_us.tools.geography.block_resolver as real_br

        monkeypatch.setattr(real_br, "reconcile_dataset_geography", _fake_reconcile)
    except ImportError:
        fake_pkg = types.ModuleType("policyengine_us.tools.geography.block_resolver")
        fake_pkg.reconcile_dataset_geography = _fake_reconcile
        monkeypatch.setitem(
            sys.modules, "policyengine_us.tools.geography.block_resolver", fake_pkg
        )

    person = pd.DataFrame(
        {
            "person_id": [1],
            "age": [35.0],
            "employment_income": [60_000.0],
            "person_household_id": [1],
            "person_spm_unit_id": [1],
            "person_family_id": [1],
            "person_tax_unit_id": [1],
            "person_marital_unit_id": [1],
        }
    )
    tables = {
        "person": person,
        "household": pd.DataFrame(
            {"household_id": [1], "household_weight": [1.0], "state_code": ["NY"]}
        ),
        "spm_unit": pd.DataFrame({"spm_unit_id": [1]}),
        "family": pd.DataFrame({"family_id": [1]}),
        "tax_unit": pd.DataFrame({"tax_unit_id": [1]}),
        "marital_unit": pd.DataFrame({"marital_unit_id": [1]}),
    }
    ds = SimpleNamespace(year=2026, data=SimpleNamespace(entity_data=tables, **tables))
    sim = _EmptyMicrosimulation(situation={}, default_input_period=2026)
    observed.clear()
    us_latest._build_simulation_from_dataset(sim, ds, sim.tax_benefit_system)

    assert len(observed) == 1
    assert observed[0][0] is True
    assert getattr(sim, "_loading_dataset", False) is False


def test_us_short_county_fips_with_state_resolves_in_wrapper():
    """Round 48 #6: state_fips=36 + short county_fips='061' resolves to 36061."""
    res = resolve_geography("us", {"state_fips": 36, "county_fips": "061"})
    assert res.attributes["county_fips"] == "36061"
    assert res.attributes["state_code"] == "NY"

    norm, res_hh = resolve_household_geography(
        "us", {"state_fips": 36, "county_fips": "061", "bedrooms": 2}
    )
    assert res_hh is not None
    assert res_hh.attributes["county_fips"] == "36061"
    assert norm["block_geoid"].startswith("36061")


def test_us_round49_short_county_ambiguity_ct_and_forwarding():
    """Round 49 #1-#3: ambiguous ZIP3+suffix rejects, CT planning region suffix resolves, pre-spine forwards 5-digit FIPS."""
    # #1: ZIP3 028 spans MA 25005 and RI 44005 -> ambiguous, must reject.
    with pytest.raises(GeographyConflictError):
        resolve_geography("us", {"three_digit_zip_code": "028", "county_fips": "005"})

    # #2: ZIP3 063 + CT planning-region short suffix '130' -> 09130 (legacy 09011).
    res_ct = resolve_geography(
        "us", {"three_digit_zip_code": "063", "county_fips": "130"}
    )
    assert res_ct.anchor == "090116501001003"
    assert res_ct.attributes["county_fips"] == "09011"

    # #3: Pre-spine model_supports_anchor=False forwards validated 5-digit county_fips.
    norm_legacy, res_legacy = resolve_household_geography(
        "us",
        {"state_code": "NY", "county_fips": "061", "bedrooms": 2},
        model_supports_anchor=False,
    )
    assert res_legacy is not None
    assert res_legacy.attributes["county_fips"] == "36061"
    assert norm_legacy["county_fips"] == "36061"


def test_us_round50_legacy_state_forwarding_type_preservation_and_postal_ambiguity():
    """Round 50 #1-#2: pre-spine state forwarding, numeric county type preservation, canonical postal ambiguity."""
    # #1a: zip_code='10001' + county_fips='061' with no state forwards state_code='NY' on pre-spine engine.
    norm_ny, res_ny = resolve_household_geography(
        "us",
        {"zip_code": "10001", "county_fips": "061"},
        model_supports_anchor=False,
    )
    assert res_ny is not None
    assert norm_ny["county_fips"] == "36061"
    assert norm_ny["state_code"] == "NY"

    # #1b: Numeric short county_fips=61 preserves numeric type on expansion (36061 int).
    norm_num, _ = resolve_household_geography(
        "us",
        {"state_code": "NY", "county_fips": 61},
        model_supports_anchor=False,
    )
    assert norm_num["county_fips"] == 36061
    assert isinstance(norm_num["county_fips"], int)

    # #2a: zcta='UNKNOWN' sentinel does not bypass ZIP3 ambiguity for 028 + 005.
    with pytest.raises(GeographyConflictError):
        resolve_geography(
            "us",
            {
                "three_digit_zip_code": "028",
                "county_fips": "005",
                "zcta": "UNKNOWN",
            },
        )

    # #2b: ZIP+4 non-ZCTA '02800-1234' + short county '005' applies ZIP3 ambiguity rule.
    with pytest.raises(GeographyConflictError):
        resolve_geography("us", {"zip_code": "02800-1234", "county_fips": "005"})


def test_us_round51_ct_planning_region_and_state_fips_forwarding():
    """Round 51 #6-#7: 5-digit CT planning region rewrites to legacy county; inferred state forwards state_fips."""
    # #6: 5-digit CT planning region '09130' rewrites to legacy '09007' on pre-spine engine.
    norm_ct, res_ct = resolve_household_geography(
        "us",
        {"state_code": "CT", "county_fips": "09130"},
        model_supports_anchor=False,
    )
    assert res_ct is not None
    assert res_ct.attributes["county_fips"] == "09007"
    assert norm_ct["county_fips"] == "09007"

    # #7: Inferred state from zip_code + county_fips forwards BOTH state_code='NY' and state_fips=36.
    norm_ny, _ = resolve_household_geography(
        "us",
        {"zip_code": "10001", "county_fips": "061"},
        model_supports_anchor=False,
    )
    assert norm_ny["state_code"] == "NY"
    assert norm_ny["state_fips"] == 36
    assert norm_ny["county_fips"] == "36061"

    # Round 52 #12: Redundant state_code='NY' still backfills missing state_fips=36 on pre-spine engine.
    norm_ny2, _ = resolve_household_geography(
        "us",
        {"state_code": "NY", "zip_code": "10001", "county_fips": "061"},
        model_supports_anchor=False,
    )
    assert norm_ny2["state_code"] == "NY"
    assert norm_ny2["state_fips"] == 36
    assert norm_ny2["county_fips"] == "36061"


def test_uk_model_passthrough_uses_reconciled_oa_geography(monkeypatch):
    """Round 54 #7: UK passthrough columns (e.g. la_code_oa) use OA-reconciled calculated values when OA spine is installed."""
    pytest.importorskip("policyengine_uk")
    import importlib.metadata

    import policyengine_uk

    if "oa_code" not in policyengine_uk.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-uk with OA geography spine")

    orig_version = importlib.metadata.version

    def _patched_version(pkg: str) -> str:
        if pkg == "policyengine-uk":
            return "2.179.2"
        return orig_version(pkg)

    monkeypatch.setattr(importlib.metadata, "version", _patched_version)

    from microdf import MicroDataFrame

    from policyengine.core import ParameterValue, Policy, Simulation
    from policyengine.outputs.local_authority_impact import LocalAuthorityImpact
    from policyengine.tax_benefit_models.uk import PolicyEngineUKDataset, UKYearData
    from policyengine.tax_benefit_models.uk.model import uk_latest

    person = MicroDataFrame(
        {
            "person_id": [1],
            "age": [35.0],
            "employment_income": [50_000.0],
            "person_benunit_id": [1],
            "person_household_id": [1],
        }
    )
    benunit = MicroDataFrame({"benunit_id": [1]})
    household = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["E00000001"],
            "la_code_oa": ["S12000033"],
            "region": ["SCOTLAND"],
        }
    )
    ds = PolicyEngineUKDataset(
        name="r54_uk_test",
        description="Round 54 UK passthrough test",
        year=2026,
        data=UKYearData(person=person, benunit=benunit, household=household),
    )
    base = Simulation(
        dataset=ds,
        tax_benefit_model_version=uk_latest,
        extra_variables={"household": ["local_authority_code"]},
    )
    base.ensure()
    assert str(base.output_dataset.data.household["la_code_oa"].iloc[0]) == "E09000001"
    assert str(base.output_dataset.data.household["region"].iloc[0]) == "LONDON"

    from datetime import datetime

    pa_param = uk_latest.get_parameter(
        "gov.hmrc.income_tax.allowances.personal_allowance.amount"
    )
    reform_policy = Policy(
        name="pa_15k",
        parameter_values=[
            ParameterValue(
                parameter=pa_param,
                value=15_000,
                start_date=datetime(2026, 1, 1),
                end_date=datetime(2026, 12, 31),
            )
        ],
    )
    ref = Simulation(
        dataset=ds,
        tax_benefit_model_version=uk_latest,
        policy=reform_policy,
        extra_variables={"household": ["local_authority_code"]},
    )
    ref.ensure()
    impact = LocalAuthorityImpact(baseline_simulation=base, reform_simulation=ref)
    impact.run()
    codes = [r["local_authority_code"] for r in (impact.local_authority_results or [])]
    assert codes == ["E09000001"]

    # Round 55 #4: RowFilterStrategy(region="SCOTLAND") reconciles OA-derived region before filtering,
    # selecting household 2 (S00135307) rather than household 1 (E00000001 with stale region="SCOTLAND").
    from policyengine.core.scoping_strategy import RowFilterStrategy

    person2 = MicroDataFrame(
        {
            "person_id": [1, 2],
            "age": [35.0, 35.0],
            "employment_income": [50_000.0, 50_000.0],
            "person_benunit_id": [1, 2],
            "person_household_id": [1, 2],
        }
    )
    benunit2 = MicroDataFrame({"benunit_id": [1, 2]})
    household2 = MicroDataFrame(
        {
            "household_id": [1, 2],
            "household_weight": [1.0, 1.0],
            "council_tax": [2_000.0, 2_000.0],
            "rent": [0.0, 0.0],
            "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
            "oa_code": ["E00000001", "S00135307"],
            "la_code_oa": ["S12000033", "E09000001"],
            "region": ["SCOTLAND", "LONDON"],
        }
    )
    ds2 = PolicyEngineUKDataset(
        name="r55_uk_scoping_test",
        description="Round 55 UK scoping test",
        year=2026,
        data=UKYearData(person=person2, benunit=benunit2, household=household2),
    )
    scoped_sim = Simulation(
        dataset=ds2,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    scoped_sim.ensure()
    out_hh = scoped_sim.output_dataset.data.household
    assert len(out_hh) == 1
    assert str(out_hh["oa_code"].iloc[0]) == "S00135307"
    assert str(out_hh["region"].iloc[0]) == "SCOTLAND"
    assert float(scoped_sim.output_dataset.data.person["income_tax"].iloc[0]) > 8_500.0

    # Round 56 #2: UK regional scoping carries observed-year OAs when target-year oa_code is blank.
    obs_hh = MicroDataFrame(
        {
            "household_id": [1, 2],
            "household_weight": [1.0, 1.0],
            "council_tax": [2_000.0, 2_000.0],
            "rent": [0.0, 0.0],
            "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
            "oa_code": ["S00135307", "E00000001"],
            "region": ["LONDON", "SCOTLAND"],
        }
    )
    tgt_hh = MicroDataFrame(
        {
            "household_id": [1, 2],
            "household_weight": [1.0, 1.0],
            "council_tax": [2_000.0, 2_000.0],
            "rent": [0.0, 0.0],
            "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
            "oa_code": ["", ""],
            "region": ["LONDON", "SCOTLAND"],
        }
    )
    ds_carried = PolicyEngineUKDataset(
        name="r56_uk_carried_oa",
        description="Round 56 carried OA scoping test",
        year=2026,
        data_year=2025,
        data=UKYearData(person=person2, benunit=benunit2, household=tgt_hh),
        data_year_data=UKYearData(person=person2, benunit=benunit2, household=obs_hh),
    )
    scoped_carried = Simulation(
        dataset=ds_carried,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    scoped_carried.ensure()
    assert len(scoped_carried.output_dataset.data.household) == 1
    assert (
        str(scoped_carried.output_dataset.data.household["oa_code"].iloc[0])
        == "S00135307"
    )
    assert (
        float(scoped_carried.output_dataset.data.person["income_tax"].iloc[0]) > 8_500.0
    )

    # Round 56 #3: Historical 2022 UK scope uses legacy Carlisle code E07000028 (abolished 2023),
    # not successor Cumberland E06000063.
    hh_2022 = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["E00096975"],
            "local_authority_code": ["E07000028"],
        }
    )
    ds_2022 = PolicyEngineUKDataset(
        name="r56_uk_2022_carlisle",
        description="Round 56 historical UK authority scoping test",
        year=2022,
        data=UKYearData(person=person, benunit=benunit, household=hh_2022),
    )
    scoped_2022 = Simulation(
        dataset=ds_2022,
        tax_benefit_model_version=uk_latest,
        extra_variables={"household": ["local_authority_code"]},
        scoping_strategy=RowFilterStrategy(
            variable_name="local_authority_code", variable_value="E07000028"
        ),
    )
    scoped_2022.ensure()
    assert (
        str(scoped_2022.output_dataset.data.household["local_authority_code"].iloc[0])
        == "E07000028"
    )


def test_us_scoping_reconciles_block_geoid_before_row_filter(monkeypatch):
    """Round 56 #1: US state scoping reconciles block_geoid before filtering on state_fips."""
    pytest.importorskip("policyengine_us")
    import policyengine_us

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from microdf import MicroDataFrame

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy
    from policyengine.tax_benefit_models.us import PolicyEngineUSDataset, USYearData
    from policyengine.tax_benefit_models.us.model import us_latest

    monkeypatch.setattr(
        type(us_latest), "require_data_certification", lambda self, *a, **kw: None
    )

    ids = [1, 2]
    weights = [1.0, 1.0]
    person = MicroDataFrame(
        {
            "person_id": ids,
            "person_weight": weights,
            "age": [35.0, 35.0],
            "employment_income": [60_000.0, 60_000.0],
            "person_household_id": ids,
            "person_spm_unit_id": ids,
            "person_family_id": ids,
            "person_tax_unit_id": ids,
            "person_marital_unit_id": ids,
        }
    )
    household = MicroDataFrame(
        {
            "household_id": ids,
            "household_weight": weights,
            "block_geoid": ["481130005021008", "360610001001001"],
            "state_fips": [36, 48],
        }
    )
    ds = PolicyEngineUSDataset(
        name="r56_us_scoping_test",
        description="Round 56 US block scoping test",
        year=2026,
        data=USYearData(
            person=person,
            household=household,
            spm_unit=MicroDataFrame({"spm_unit_id": ids, "spm_unit_weight": weights}),
            family=MicroDataFrame({"family_id": ids, "family_weight": weights}),
            tax_unit=MicroDataFrame({"tax_unit_id": ids, "tax_unit_weight": weights}),
            marital_unit=MicroDataFrame(
                {"marital_unit_id": ids, "marital_unit_weight": weights}
            ),
        ),
    )
    sim_ny = Simulation(
        dataset=ds,
        tax_benefit_model_version=us_latest,
        extra_variables={"household": ["state_fips", "state_code", "block_geoid"]},
        scoping_strategy=RowFilterStrategy(
            variable_name="state_fips", variable_value=36
        ),
    )
    sim_ny.ensure()
    assert len(sim_ny.output_dataset.data.household) == 1
    assert int(sim_ny.output_dataset.data.household["household_id"].iloc[0]) == 2
    assert (
        str(sim_ny.output_dataset.data.household["block_geoid"].iloc[0])
        == "360610001001001"
    )
    assert int(sim_ny.output_dataset.data.household["state_fips"].iloc[0]) == 36
    assert (
        float(sim_ny.output_dataset.data.tax_unit["state_income_tax"].iloc[0]) > 2_000.0
    )

    # Round 57 P1 #5: US county-name scoping reconciles `county` from block_geoid.
    from policyengine.core.scoping_strategy import RegionGroupStrategy

    hh_county = MicroDataFrame(
        {
            "household_id": ids,
            "household_weight": weights,
            "block_geoid": ["481130005021008", "360610001001001"],
            "county": ["NEW_YORK_COUNTY_NY", "DALLAS_COUNTY_TX"],
        }
    )
    ds_county = PolicyEngineUSDataset(
        name="r57_us_county_scope",
        description="Round 57 US county scoping test",
        year=2026,
        data=USYearData(
            person=person,
            household=hh_county,
            spm_unit=MicroDataFrame({"spm_unit_id": ids, "spm_unit_weight": weights}),
            family=MicroDataFrame({"family_id": ids, "family_weight": weights}),
            tax_unit=MicroDataFrame({"tax_unit_id": ids, "tax_unit_weight": weights}),
            marital_unit=MicroDataFrame(
                {"marital_unit_id": ids, "marital_unit_weight": weights}
            ),
        ),
    )
    sim_nyc_county = Simulation(
        dataset=ds_county,
        tax_benefit_model_version=us_latest,
        extra_variables={"household": ["county", "block_geoid"]},
        scoping_strategy=RowFilterStrategy(
            variable_name="county", variable_value="NEW_YORK_COUNTY_NY"
        ),
    )
    sim_nyc_county.ensure()
    assert (
        int(sim_nyc_county.output_dataset.data.household["household_id"].iloc[0]) == 2
    )
    assert (
        str(sim_nyc_county.output_dataset.data.household["block_geoid"].iloc[0])
        == "360610001001001"
    )

    # Round 57 P1 #7: RegionGroupStrategy and additional_filters synthesize missing derived columns
    # on block-only and mixed anchor+legacy US tables.
    hh_block_only = MicroDataFrame(
        {
            "household_id": ids,
            "household_weight": weights,
            "block_geoid": ["481130005021008", "360610001001001"],
        }
    )
    ds_block_only = PolicyEngineUSDataset(
        name="r57_us_block_only",
        description="Round 57 US block-only grouped scoping test",
        year=2026,
        data=USYearData(
            person=person,
            household=hh_block_only,
            spm_unit=MicroDataFrame({"spm_unit_id": ids, "spm_unit_weight": weights}),
            family=MicroDataFrame({"family_id": ids, "family_weight": weights}),
            tax_unit=MicroDataFrame({"tax_unit_id": ids, "tax_unit_weight": weights}),
            marital_unit=MicroDataFrame(
                {"marital_unit_id": ids, "marital_unit_weight": weights}
            ),
        ),
    )
    sim_grp = Simulation(
        dataset=ds_block_only,
        tax_benefit_model_version=us_latest,
        scoping_strategy=RegionGroupStrategy(
            members=[RowFilterStrategy(variable_name="state_fips", variable_value=36)]
        ),
    )
    sim_grp.ensure()
    assert int(sim_grp.output_dataset.data.household["household_id"].iloc[0]) == 2

    sim_addl = Simulation(
        dataset=ds_block_only,
        tax_benefit_model_version=us_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="block_geoid",
            variable_value="360610001001001",
            additional_filters={"state_fips": 36},
        ),
    )
    sim_addl.ensure()
    assert int(sim_addl.output_dataset.data.household["household_id"].iloc[0]) == 2

    hh_mixed = MicroDataFrame(
        {
            "household_id": ids,
            "household_weight": weights,
            "block_geoid": ["360610001001001", ""],
            "zip_code": ["", "75201"],
        }
    )
    ds_mixed = PolicyEngineUSDataset(
        name="r57_us_mixed_scope",
        description="Round 57 US mixed block+legacy scoping test",
        year=2026,
        data=USYearData(
            person=person,
            household=hh_mixed,
            spm_unit=MicroDataFrame({"spm_unit_id": ids, "spm_unit_weight": weights}),
            family=MicroDataFrame({"family_id": ids, "family_weight": weights}),
            tax_unit=MicroDataFrame({"tax_unit_id": ids, "tax_unit_weight": weights}),
            marital_unit=MicroDataFrame(
                {"marital_unit_id": ids, "marital_unit_weight": weights}
            ),
        ),
    )
    sim_mixed_tx = Simulation(
        dataset=ds_mixed,
        tax_benefit_model_version=us_latest,
        scoping_strategy=RegionGroupStrategy(
            members=[RowFilterStrategy(variable_name="state_fips", variable_value=48)]
        ),
    )
    sim_mixed_tx.ensure()
    assert int(sim_mixed_tx.output_dataset.data.household["household_id"].iloc[0]) == 2


def test_uk_round57_scoping_regressions(monkeypatch):
    """Round 57 UK scoping regressions (P0 #3, P0 #4, P1 #6, P1 #7)."""
    pytest.importorskip("policyengine_uk")
    import importlib.metadata

    import policyengine_uk

    if "oa_code" not in policyengine_uk.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-uk with OA geography spine")

    orig_version = importlib.metadata.version

    def _patched_version(pkg: str) -> str:
        if pkg == "policyengine-uk":
            return "2.179.2"
        return orig_version(pkg)

    monkeypatch.setattr(importlib.metadata, "version", _patched_version)

    from microdf import MicroDataFrame

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import (
        RegionGroupStrategy,
        RowFilterStrategy,
    )
    from policyengine.tax_benefit_models.uk import PolicyEngineUKDataset, UKYearData
    from policyengine.tax_benefit_models.uk.model import uk_latest

    monkeypatch.setattr(
        type(uk_latest), "require_data_certification", lambda self, *a, **kw: None
    )

    person1 = MicroDataFrame(
        {
            "person_id": [1],
            "age": [35.0],
            "employment_income": [50_000.0],
            "person_benunit_id": [1],
            "person_household_id": [1],
        }
    )
    benunit1 = MicroDataFrame({"benunit_id": [1]})

    # P0 #3: Blank 2026 oa_code with London lsoa_code="E01000001" moves away from 2025 S00135307.
    obs_hh = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["S00135307"],
        }
    )
    tgt_move_hh = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": [""],
            "lsoa_code": ["E01000001"],
        }
    )
    ds_move = PolicyEngineUKDataset(
        name="r57_uk_lsoa_move",
        description="Round 57 UK LSOA move test",
        year=2026,
        data_year=2025,
        data=UKYearData(person=person1, benunit=benunit1, household=tgt_move_hh),
        data_year_data=UKYearData(person=person1, benunit=benunit1, household=obs_hh),
    )
    with pytest.raises(ValueError, match="No households found matching"):
        Simulation(
            dataset=ds_move,
            tax_benefit_model_version=uk_latest,
            scoping_strategy=RowFilterStrategy(
                variable_name="region", variable_value="SCOTLAND"
            ),
        ).ensure()
    sim_london = Simulation(
        dataset=ds_move,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="LONDON"
        ),
    )
    sim_london.ensure()
    assert float(sim_london.output_dataset.data.person["income_tax"].iloc[0]) < 8_000.0

    # P0 #4: Historical 2022 Bristol keeps BRISTOL_CITY_OF (valid enum member) without crashing.
    hh_bristol = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["E00073143"],
            "local_authority": ["BRISTOL_CITY_OF"],
        }
    )
    ds_bristol = PolicyEngineUKDataset(
        name="r57_uk_2022_bristol",
        description="Round 57 UK 2022 Bristol LA test",
        year=2022,
        data=UKYearData(person=person1, benunit=benunit1, household=hh_bristol),
    )
    for strat in (
        RowFilterStrategy(variable_name="region", variable_value="SOUTH_WEST"),
        RowFilterStrategy(
            variable_name="local_authority", variable_value="BRISTOL_CITY_OF"
        ),
    ):
        sim_b = Simulation(
            dataset=ds_bristol,
            tax_benefit_model_version=uk_latest,
            extra_variables={"household": ["local_authority"]},
            scoping_strategy=strat,
        )
        sim_b.ensure()
        assert (
            str(sim_b.output_dataset.data.household["local_authority"].iloc[0])
            == "BRISTOL_CITY_OF"
        )

    # P1 #6: RowFilterStrategy on oa_code matches carried observed-year OA and lowercase OA.
    tgt_carry_hh = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": [""],
        }
    )
    ds_carry_oa = PolicyEngineUKDataset(
        name="r57_uk_carry_oa_filter",
        description="Round 57 UK carried OA filter test",
        year=2026,
        data_year=2025,
        data=UKYearData(person=person1, benunit=benunit1, household=tgt_carry_hh),
        data_year_data=UKYearData(person=person1, benunit=benunit1, household=obs_hh),
    )
    sim_oa_carry = Simulation(
        dataset=ds_carry_oa,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="oa_code", variable_value="S00135307"
        ),
    )
    sim_oa_carry.ensure()
    assert (
        str(sim_oa_carry.output_dataset.data.household["oa_code"].iloc[0])
        == "S00135307"
    )

    hh_lower = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["s00135307"],
        }
    )
    ds_lower = PolicyEngineUKDataset(
        name="r57_uk_lower_oa",
        description="Round 57 UK lowercase OA filter test",
        year=2026,
        data=UKYearData(person=person1, benunit=benunit1, household=hh_lower),
    )
    sim_lower = Simulation(
        dataset=ds_lower,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RegionGroupStrategy(
            members=[
                RowFilterStrategy(variable_name="region", variable_value="SCOTLAND")
            ]
        ),
    )
    sim_lower.ensure()
    assert (
        str(sim_lower.output_dataset.data.household["oa_code"].iloc[0]).upper()
        == "S00135307"
    )
    assert float(sim_lower.output_dataset.data.person["income_tax"].iloc[0]) > 8_500.0

    sim_lower_oa = Simulation(
        dataset=ds_lower,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="oa_code", variable_value="S00135307"
        ),
    )
    sim_lower_oa.ensure()
    assert (
        str(sim_lower_oa.output_dataset.data.household["oa_code"].iloc[0]).upper()
        == "S00135307"
    )

    # Round 58 P0 #8: 2025 Scottish OA + stale WALES -> 2026 blank OA + repeated WALES
    # + London LSOA E01000001 moves to London (rejected by Wales scope, selected by London scope).
    obs_stale_wales = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["S00135307"],
            "region": ["WALES"],
        }
    )
    tgt_london_move = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": [""],
            "region": ["WALES"],
            "lsoa_code": ["E01000001"],
        }
    )
    ds_wales_move = PolicyEngineUKDataset(
        name="r58_uk_wales_move",
        description="Round 58 UK stale WALES + London LSOA move",
        year=2026,
        data_year=2025,
        data=UKYearData(person=person1, benunit=benunit1, household=tgt_london_move),
        data_year_data=UKYearData(
            person=person1, benunit=benunit1, household=obs_stale_wales
        ),
    )
    with pytest.raises(ValueError, match="No households found matching"):
        Simulation(
            dataset=ds_wales_move,
            tax_benefit_model_version=uk_latest,
            scoping_strategy=RowFilterStrategy(
                variable_name="region", variable_value="WALES"
            ),
        ).ensure()
    sim_lon_moved = Simulation(
        dataset=ds_wales_move,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="LONDON"
        ),
    )
    sim_lon_moved.ensure()
    assert (
        str(sim_lon_moved.output_dataset.data.household["oa_code"].iloc[0])
        == "E00000001"
    )

    # Round 58 P1 #3: UK legacy region="LONDON" matches default-BRMA OA E00003599,
    # and legacy integer region=11 matches region="SCOTLAND".
    hh_legacy_lon = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "region": ["LONDON"],
        }
    )
    ds_legacy_lon = PolicyEngineUKDataset(
        name="r58_uk_legacy_lon",
        description="Round 58 UK legacy London default-BRMA OA",
        year=2026,
        data=UKYearData(person=person1, benunit=benunit1, household=hh_legacy_lon),
    )
    sim_brma_oa = Simulation(
        dataset=ds_legacy_lon,
        tax_benefit_model_version=uk_latest,
        extra_variables={"household": ["oa_code"]},
        scoping_strategy=RowFilterStrategy(
            variable_name="oa_code", variable_value="E00003599"
        ),
    )
    sim_brma_oa.ensure()
    assert (
        str(sim_brma_oa.output_dataset.data.household["oa_code"].iloc[0]) == "E00003599"
    )

    hh_legacy_ord = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "region": [11],
        }
    )
    ds_legacy_ord = PolicyEngineUKDataset(
        name="r58_uk_legacy_ord",
        description="Round 58 UK legacy integer region=11",
        year=2026,
        data=UKYearData(person=person1, benunit=benunit1, household=hh_legacy_ord),
    )
    sim_ord_scot = Simulation(
        dataset=ds_legacy_ord,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    sim_ord_scot.ensure()
    assert (
        float(sim_ord_scot.output_dataset.data.person["income_tax"].iloc[0]) > 8_500.0
    )


def test_us_round58_wrapper_and_managed_scoping_regressions(monkeypatch):
    """Round 58 US regressions in policyengine.py (P0 #6, P0 #7, P1 #4, P1 #5)."""
    pytest.importorskip("policyengine_us")
    import pandas as pd
    import policyengine_us

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from microdf import MicroDataFrame
    from policyengine_us.data import USMultiYearDataset, USSingleYearDataset

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy
    from policyengine.tax_benefit_models.us import PolicyEngineUSDataset, USYearData
    from policyengine.tax_benefit_models.us.managed_scope import scope_native_history
    from policyengine.tax_benefit_models.us.model import us_latest

    monkeypatch.setattr(
        type(us_latest), "require_data_certification", lambda self, *a, **kw: None
    )

    def _mk_us_ds(name, n, hh_dict, income=50_000.0):
        ids = list(range(1, n + 1))
        weights = [1.0] * n
        return PolicyEngineUSDataset(
            name=name,
            description=name,
            year=2026,
            data=USYearData(
                person=MicroDataFrame(
                    {
                        "person_id": ids,
                        "person_weight": weights,
                        "age": [35.0] * n,
                        "employment_income": [income] * n,
                        "person_household_id": ids,
                        "person_spm_unit_id": ids,
                        "person_family_id": ids,
                        "person_tax_unit_id": ids,
                        "person_marital_unit_id": ids,
                    }
                ),
                household=MicroDataFrame(
                    {"household_id": ids, "household_weight": weights, **hh_dict}
                ),
                spm_unit=MicroDataFrame(
                    {"spm_unit_id": ids, "spm_unit_weight": weights}
                ),
                family=MicroDataFrame({"family_id": ids, "family_weight": weights}),
                tax_unit=MicroDataFrame(
                    {"tax_unit_id": ids, "tax_unit_weight": weights}
                ),
                marital_unit=MicroDataFrame(
                    {"marital_unit_id": ids, "marital_unit_weight": weights}
                ),
            ),
        )

    # P0 #6: Text "False" in nullable string in_yonkers does NOT trigger Yonkers tax.
    ds_yonk = _mk_us_ds(
        "r58_us_yonk_text_false",
        2,
        {
            "county_fips": ["36119", "36119"],
            "in_yonkers": pd.Series(["False", pd.NA], dtype="string"),
        },
        income=50_000.0,
    )
    sim_yonk = Simulation(
        dataset=ds_yonk,
        tax_benefit_model_version=us_latest,
        extra_variables={"tax_unit": ["ny_yonkers_income_tax"]},
    )
    sim_yonk.ensure()
    assert (
        float(sim_yonk.output_dataset.data.tax_unit["ny_yonkers_income_tax"].iloc[0])
        == 0.0
    )

    # P0 #7: Managed scoping reconciles block_geoid before filtering state_fips=36.
    ids2 = [1, 2]
    native_single = USSingleYearDataset(
        time_period=2026,
        person=pd.DataFrame(
            {
                "person_id": ids2,
                "person_household_id": ids2,
                "person_spm_unit_id": ids2,
                "person_family_id": ids2,
                "person_tax_unit_id": ids2,
                "person_marital_unit_id": ids2,
                "age": [35, 35],
            }
        ),
        household=pd.DataFrame(
            {
                "household_id": ids2,
                "household_weight": [1.0, 1.0],
                "block_geoid": ["481130005021008", "360610001001001"],
                "state_fips": [36, 48],
            }
        ),
        spm_unit=pd.DataFrame({"spm_unit_id": ids2}),
        family=pd.DataFrame({"family_id": ids2}),
        tax_unit=pd.DataFrame({"tax_unit_id": ids2}),
        marital_unit=pd.DataFrame({"marital_unit_id": ids2}),
    )
    managed_scoped, _ = scope_native_history(
        USMultiYearDataset(datasets=[native_single]),
        RowFilterStrategy(variable_name="state_fips", variable_value=36),
    )
    assert managed_scoped[2026].household["household_id"].tolist() == [2]

    # P1 #4: Compatible zip_code="10008" on block 360610002011000 stays zip_code="10008"
    # while zcta is "10002".
    ds_zip = _mk_us_ds(
        "r58_us_zip_vs_zcta",
        1,
        {"block_geoid": ["360610002011000"], "zip_code": ["10008"]},
    )
    sim_zip_ok = Simulation(
        dataset=ds_zip,
        tax_benefit_model_version=us_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="zip_code",
            variable_value="10008",
            additional_filters={"zcta": "10002"},
        ),
    )
    sim_zip_ok.ensure()
    assert len(sim_zip_ok.output_dataset.data.household) == 1
    with pytest.raises(ValueError, match="No households found matching"):
        Simulation(
            dataset=ds_zip,
            tax_benefit_model_version=us_latest,
            scoping_strategy=RowFilterStrategy(
                variable_name="zip_code", variable_value="10002"
            ),
        ).ensure()

    # P1 #5: ZIP3, derived locality flags (in_nyc), and anchorless APO state_fips=0/ZIP3="090".
    ds_flags = _mk_us_ds(
        "r58_us_flags_zip3",
        1,
        {"block_geoid": ["360610001001001"], "in_nyc": [False]},
    )
    sim_zip3 = Simulation(
        dataset=ds_flags,
        tax_benefit_model_version=us_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="three_digit_zip_code",
            variable_value="100",
            additional_filters={"in_nyc": True},
        ),
    )
    sim_zip3.ensure()
    assert len(sim_zip3.output_dataset.data.household) == 1
    with pytest.raises(ValueError, match="No households found matching"):
        Simulation(
            dataset=ds_flags,
            tax_benefit_model_version=us_latest,
            scoping_strategy=RowFilterStrategy(
                variable_name="in_nyc", variable_value=False
            ),
        ).ensure()

    ds_apo = _mk_us_ds("r58_us_apo", 1, {"zip_code": ["09012"]})
    sim_apo = Simulation(
        dataset=ds_apo,
        tax_benefit_model_version=us_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="state_fips",
            variable_value=0,
            additional_filters={"three_digit_zip_code": "090"},
        ),
    )
    scoped_apo = us_latest._scoped_input_tables(sim_apo)
    assert len(scoped_apo["household"]) == 1
    assert str(scoped_apo["household"]["zip_code"].iloc[0]) == "09012"


def test_round59_us_and_uk_scoping_regressions(monkeypatch):
    """Round 59 P0 #3/#4 and P1 #1/#2 wrapper scoping regression tests."""
    import importlib.metadata

    pytest.importorskip("policyengine_us")
    pytest.importorskip("policyengine_uk")
    orig_version = importlib.metadata.version

    def _patched_version(pkg: str) -> str:
        if pkg == "policyengine-uk":
            return "2.179.2"
        return orig_version(pkg)

    monkeypatch.setattr(importlib.metadata, "version", _patched_version)
    import pandas as pd
    from microdf import MicroDataFrame
    from policyengine_us.data.dataset_schema import (
        USMultiYearDataset,
        USSingleYearDataset,
    )

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy
    from policyengine.tax_benefit_models.uk import PolicyEngineUKDataset, UKYearData
    from policyengine.tax_benefit_models.uk.model import uk_latest
    from policyengine.tax_benefit_models.us import PolicyEngineUSDataset, USYearData
    from policyengine.tax_benefit_models.us.managed_scope import scope_native_history
    from policyengine.tax_benefit_models.us.model import us_latest

    monkeypatch.setattr(
        type(us_latest), "require_data_certification", lambda self, *a, **kw: None
    )
    monkeypatch.setattr(
        type(uk_latest), "require_data_certification", lambda self, *a, **kw: None
    )

    # P0 #4: Reordered household_ids across years do not cross-contaminate managed scoping.
    def _native_yr(yr, ids, state_fips):
        return USSingleYearDataset(
            time_period=yr,
            person=pd.DataFrame(
                {
                    "person_id": ids,
                    "person_household_id": ids,
                    "person_tax_unit_id": ids,
                    "person_family_id": ids,
                    "person_spm_unit_id": ids,
                    "person_marital_unit_id": ids,
                    "age": [35, 35],
                }
            ),
            household=pd.DataFrame(
                {
                    "household_id": ids,
                    "household_weight": [1.0, 1.0],
                    "state_fips": state_fips,
                }
            ),
            spm_unit=pd.DataFrame({"spm_unit_id": ids}),
            family=pd.DataFrame({"family_id": ids}),
            tax_unit=pd.DataFrame({"tax_unit_id": ids}),
            marital_unit=pd.DataFrame({"marital_unit_id": ids}),
        )

    history = USMultiYearDataset(
        datasets=[
            _native_yr(2025, [1, 2], [36, 6]),
            _native_yr(2026, [2, 1], [36, 6]),
        ]
    )
    with pytest.raises(
        ValueError, match="Managed scoping requires the same ordered cohort every year"
    ):
        scope_native_history(
            history, RowFilterStrategy(variable_name="state_fips", variable_value=36)
        )

    # P0 #3: state_name=7 is DC (FIPS 11) and county_str="New York County, NY" resolves cleanly.
    def _mk_us_1(name, hh_extra):
        ids = [1]
        weights = [1.0]
        return PolicyEngineUSDataset(
            name=name,
            description=name,
            year=2026,
            data=USYearData(
                person=MicroDataFrame(
                    {
                        "person_id": ids,
                        "person_weight": weights,
                        "age": [35.0],
                        "employment_income": [60_000.0],
                        "person_household_id": ids,
                        "person_spm_unit_id": ids,
                        "person_family_id": ids,
                        "person_tax_unit_id": ids,
                        "person_marital_unit_id": ids,
                    }
                ),
                household=MicroDataFrame(
                    {"household_id": ids, "household_weight": weights, **hh_extra}
                ),
                spm_unit=MicroDataFrame(
                    {"spm_unit_id": ids, "spm_unit_weight": weights}
                ),
                family=MicroDataFrame({"family_id": ids, "family_weight": weights}),
                tax_unit=MicroDataFrame(
                    {"tax_unit_id": ids, "tax_unit_weight": weights}
                ),
                marital_unit=MicroDataFrame(
                    {"marital_unit_id": ids, "marital_unit_weight": weights}
                ),
            ),
        )

    sim_dc = Simulation(
        dataset=_mk_us_1("r59_dc", {"state_name": [7]}),
        tax_benefit_model_version=us_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="state_fips", variable_value=11
        ),
    )
    assert len(us_latest._scoped_input_tables(sim_dc)["household"]) == 1

    sim_nyc_str = Simulation(
        dataset=_mk_us_1("r59_cstr", {"county_str": ["New York County, NY"]}),
        tax_benefit_model_version=us_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="county_fips", variable_value="36061"
        ),
    )
    assert len(us_latest._scoped_input_tables(sim_nyc_str)["household"]) == 1

    # P1 #1 & #2: UK scoping preserves row-wise canonical+alias LA codes and partial observed IDs.
    person2 = MicroDataFrame(
        {
            "person_id": [1, 2],
            "person_weight": [1.0, 1.0],
            "age": [35.0, 35.0],
            "employment_income": [50_000.0, 50_000.0],
            "person_benunit_id": [1, 2],
            "person_household_id": [1, 2],
        }
    )
    benunit2 = MicroDataFrame({"benunit_id": [1, 2], "benunit_weight": [1.0, 1.0]})
    hh_alias = MicroDataFrame(
        {
            "household_id": [1, 2],
            "household_weight": [1.0, 1.0],
            "council_tax": [2_000.0, 2_000.0],
            "rent": [0.0, 0.0],
            "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
            "local_authority_code": ["", "E09000001"],
            "la_code_oa": ["S12000036", ""],
        }
    )
    ds_alias = PolicyEngineUKDataset(
        name="r59_uk_alias_coalesce",
        description="Round 59 UK canonical + alias LA scoping",
        year=2026,
        data=UKYearData(person=person2, benunit=benunit2, household=hh_alias),
    )
    sim_uk_alias = Simulation(
        dataset=ds_alias,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    sim_uk_alias.ensure()
    assert sim_uk_alias.output_dataset.data.household["household_id"].tolist() == [1]

    person1 = MicroDataFrame(
        {
            "person_id": [1],
            "person_weight": [1.0],
            "age": [35.0],
            "employment_income": [50_000.0],
            "person_benunit_id": [1],
            "person_household_id": [1],
        }
    )
    benunit1 = MicroDataFrame({"benunit_id": [1], "benunit_weight": [1.0]})
    obs_hh1 = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "oa_code": ["S00135307"],
        }
    )
    tgt_hh2 = MicroDataFrame(
        {
            "household_id": [1, 2],
            "household_weight": [1.0, 1.0],
            "council_tax": [2_000.0, 2_000.0],
            "rent": [0.0, 0.0],
            "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
            "oa_code": ["", "E00000001"],
        }
    )
    ds_partial = PolicyEngineUKDataset(
        name="r59_uk_partial_obs",
        description="Round 59 UK partial observed ID carry-forward",
        year=2026,
        data_year=2024,
        data=UKYearData(person=person2, benunit=benunit2, household=tgt_hh2),
        data_year_data=UKYearData(person=person1, benunit=benunit1, household=obs_hh1),
    )
    sim_uk_partial = Simulation(
        dataset=ds_partial,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    sim_uk_partial.ensure()
    assert sim_uk_partial.output_dataset.data.household["household_id"].tolist() == [1]

    # Round 60 P1 #3: Column order [household_id, state_name=7, state_code_str=""] keeps DC (FIPS 11).
    hist_dc = USMultiYearDataset(
        datasets=[
            USSingleYearDataset(
                time_period=2025,
                person=pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_tax_unit_id": [1],
                        "person_family_id": [1],
                        "person_spm_unit_id": [1],
                        "person_marital_unit_id": [1],
                        "age": [35],
                    }
                ),
                household=pd.DataFrame(
                    {
                        "household_id": [1],
                        "household_weight": [1.0],
                        "state_name": [7],
                        "state_code_str": [""],
                    }
                ),
                spm_unit=pd.DataFrame({"spm_unit_id": [1]}),
                family=pd.DataFrame({"family_id": [1]}),
                tax_unit=pd.DataFrame({"tax_unit_id": [1]}),
                marital_unit=pd.DataFrame({"marital_unit_id": [1]}),
            ),
            _native_yr(2026, [1, 2], [0, 6]),
        ]
    )
    scoped_dc, _ = scope_native_history(
        hist_dc, RowFilterStrategy(variable_name="state_fips", variable_value=11)
    )
    assert scoped_dc[2025].household["household_id"].tolist() == [1]
    assert scoped_dc[2026].household["household_id"].tolist() == [1]

    # Round 60 P1 #4: Integral float county_fips=[18097.0, 18089.0] matches county_fips="18097".
    hist_float_cf = USMultiYearDataset(
        datasets=[
            USSingleYearDataset(
                time_period=2026,
                person=pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_tax_unit_id": [1, 2],
                        "person_family_id": [1, 2],
                        "person_spm_unit_id": [1, 2],
                        "person_marital_unit_id": [1, 2],
                        "age": [35, 35],
                    }
                ),
                household=pd.DataFrame(
                    {
                        "household_id": [1, 2],
                        "household_weight": [1.0, 1.0],
                        "state_fips": [18, 18],
                        "county_fips": [18097.0, 18089.0],
                    }
                ),
                spm_unit=pd.DataFrame({"spm_unit_id": [1, 2]}),
                family=pd.DataFrame({"family_id": [1, 2]}),
                tax_unit=pd.DataFrame({"tax_unit_id": [1, 2]}),
                marital_unit=pd.DataFrame({"marital_unit_id": [1, 2]}),
            )
        ]
    )
    scoped_cf, _ = scope_native_history(
        hist_float_cf,
        RowFilterStrategy(variable_name="county_fips", variable_value="18097"),
    )
    assert scoped_cf[2026].household["household_id"].tolist() == [1]

    # Round 60 P1 #5 / Round 61 P1 #8: Legacy UK aliases la_code and region_name scope to SCOTLAND
    # AND execute with Scottish OA S00141165 / Scottish income tax (not London/England).
    person1_30k = MicroDataFrame(
        {
            "person_id": [1],
            "person_weight": [1.0],
            "age": [35.0],
            "employment_income": [30_000.0],
            "person_benunit_id": [1],
            "person_household_id": [1],
        }
    )
    hh_legacy_la = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "la_code": ["S12000036"],
        }
    )
    ds_legacy_la = PolicyEngineUKDataset(
        name="r60_uk_legacy_la_code",
        description="Round 60/61 UK legacy la_code scoping and Scottish tax execution",
        year=2026,
        data=UKYearData(person=person1_30k, benunit=benunit1, household=hh_legacy_la),
    )
    sim_legacy_la = Simulation(
        dataset=ds_legacy_la,
        tax_benefit_model_version=uk_latest,
        extra_variables={"household": ["oa_code"]},
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    sim_legacy_la.ensure()
    assert sim_legacy_la.output_dataset.data.household["household_id"].tolist() == [1]
    assert (
        str(sim_legacy_la.output_dataset.data.household["oa_code"].iloc[0])
        == "S00141165"
    )
    assert float(
        sim_legacy_la.output_dataset.data.person["income_tax"].iloc[0]
    ) == pytest.approx(3_451.07, abs=5.0)

    # Round 62 P1 #8: Numeric RowFilterStrategy(region=11) matches Float64 region=[11.0].
    hh_float_reg = MicroDataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "council_tax": [2_000.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
            "region": [11.0],
        }
    )
    ds_float_reg = PolicyEngineUKDataset(
        name="r62_uk_float_region_filter",
        description="Round 62 UK numeric region filter on float ordinal",
        year=2026,
        data=UKYearData(person=person1_30k, benunit=benunit1, household=hh_float_reg),
    )
    sim_float_reg = Simulation(
        dataset=ds_float_reg,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(variable_name="region", variable_value=11),
    )
    sim_float_reg.ensure()
    assert sim_float_reg.output_dataset.data.household["household_id"].tolist() == [1]
    sim_float_reg_str = Simulation(
        dataset=ds_float_reg,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    sim_float_reg_str.ensure()
    assert sim_float_reg_str.output_dataset.data.household["household_id"].tolist() == [
        1
    ]

    # Round 63 P1 #8 & #9: RegionGroupStrategy and order-independent mixed UK enum filter lists.
    from policyengine.core.scoping_strategy import RegionGroupStrategy

    person2_30k = MicroDataFrame(
        {
            "person_id": [1, 2],
            "age": [35.0, 35.0],
            "employment_income": [30_000.0, 30_000.0],
            "person_benunit_id": [1, 2],
            "person_household_id": [1, 2],
        }
    )
    benunit2 = MicroDataFrame({"benunit_id": [1, 2]})
    hh_two_reg = MicroDataFrame(
        {
            "household_id": [1, 2],
            "household_weight": [1.0, 1.0],
            "council_tax": [2_000.0, 2_000.0],
            "rent": [0.0, 0.0],
            "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
            "region": [11.0, 7.0],
        }
    )
    ds_two_reg = PolicyEngineUKDataset(
        name="r63_uk_two_region_float",
        description="Round 63 UK RegionGroupStrategy and mixed enum list",
        year=2026,
        data=UKYearData(person=person2_30k, benunit=benunit2, household=hh_two_reg),
    )
    for strat in (
        RegionGroupStrategy(
            members=[
                RowFilterStrategy(variable_name="region", variable_value="SCOTLAND")
            ]
        ),
        RegionGroupStrategy(
            members=[RowFilterStrategy(variable_name="region", variable_value=11)]
        ),
    ):
        sim_grp_uk = Simulation(
            dataset=ds_two_reg,
            tax_benefit_model_version=uk_latest,
            scoping_strategy=strat,
        )
        sim_grp_uk.ensure()
        assert sim_grp_uk.output_dataset.data.household["household_id"].tolist() == [1]

    for mixed_vals in ([11, "LONDON"], ["LONDON", 11]):
        sim_mix = Simulation(
            dataset=ds_two_reg,
            tax_benefit_model_version=uk_latest,
            scoping_strategy=RowFilterStrategy(
                variable_name="region", variable_value=mixed_vals
            ),
        )
        sim_mix.ensure()
        assert sorted(
            sim_mix.output_dataset.data.household["household_id"].tolist()
        ) == [1, 2]

    # Round 64 P1 #1: UK region_name alias normalizes across numeric/string filter and column representations.
    for stored_rn, filter_rn in (([11], "SCOTLAND"), (["SCOTLAND"], 11)):
        hh_rn = MicroDataFrame(
            {
                "household_id": [1],
                "household_weight": [1.0],
                "council_tax": [2_000.0],
                "rent": [0.0],
                "tenure_type": ["OWNED_OUTRIGHT"],
                "region_name": stored_rn,
            }
        )
        ds_rn = PolicyEngineUKDataset(
            name=f"r64_uk_region_name_{type(stored_rn[0]).__name__}",
            description="Round 64 UK region_name alias enum normalization",
            year=2026,
            data=UKYearData(person=person1_30k, benunit=benunit1, household=hh_rn),
        )
        sim_rn = Simulation(
            dataset=ds_rn,
            tax_benefit_model_version=uk_latest,
            scoping_strategy=RowFilterStrategy(
                variable_name="region_name", variable_value=filter_rn
            ),
        )
        sim_rn.ensure()
        assert sim_rn.output_dataset.data.household["household_id"].tolist() == [1]


def test_us_round63_enum_scoping_regressions(monkeypatch):
    """Round 63 P1 #7: US enum filters work across string and numeric stored representations (managed & unmanaged)."""
    pytest.importorskip("policyengine_us")
    import importlib.metadata

    import policyengine_us

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    orig_version = importlib.metadata.version

    def _patched_version(pkg: str) -> str:
        if pkg == "policyengine-us":
            return "1.613.0"
        return orig_version(pkg)

    monkeypatch.setattr(importlib.metadata, "version", _patched_version)

    import pandas as pd
    from microdf import MicroDataFrame
    from policyengine_us.data import USMultiYearDataset, USSingleYearDataset

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy
    from policyengine.tax_benefit_models.us import PolicyEngineUSDataset, USYearData
    from policyengine.tax_benefit_models.us.managed_scope import scope_native_history
    from policyengine.tax_benefit_models.us.model import us_latest

    monkeypatch.setattr(
        type(us_latest), "require_data_certification", lambda self, *a, **kw: None
    )

    ids = [1, 2]
    weights = [1.0, 1.0]
    person = MicroDataFrame(
        {
            "person_id": ids,
            "person_weight": weights,
            "person_household_id": ids,
            "person_tax_unit_id": ids,
            "person_family_id": ids,
            "person_spm_unit_id": ids,
            "person_marital_unit_id": ids,
            "age": [35, 35],
            "employment_income": [50_000.0, 50_000.0],
        }
    )

    for stored_states in (["NY", "TX"], [32, 43]):
        hh = MicroDataFrame(
            {
                "household_id": ids,
                "household_weight": weights,
                "state_name": stored_states,
            }
        )
        tables = {
            "person": person,
            "household": hh,
            "spm_unit": MicroDataFrame(
                {"spm_unit_id": ids, "spm_unit_weight": weights}
            ),
            "family": MicroDataFrame({"family_id": ids, "family_weight": weights}),
            "tax_unit": MicroDataFrame(
                {"tax_unit_id": ids, "tax_unit_weight": weights}
            ),
            "marital_unit": MicroDataFrame(
                {"marital_unit_id": ids, "marital_unit_weight": weights}
            ),
        }
        ds = PolicyEngineUSDataset(
            name=f"r63_us_enum_{type(stored_states[0]).__name__}",
            description="Round 63 US enum filter representation independence",
            year=2026,
            data=USYearData(**tables),
        )
        native_ds = USMultiYearDataset(
            datasets=[
                USSingleYearDataset(
                    time_period=2026,
                    **{k: pd.DataFrame(v) for k, v in tables.items()},
                )
            ]
        )
        for filter_val in ("NY", 32):
            strat = RowFilterStrategy(
                variable_name="state_name", variable_value=filter_val
            )
            sim = Simulation(
                dataset=ds,
                tax_benefit_model_version=us_latest,
                scoping_strategy=strat,
            )
            sim.ensure()
            assert sim.output_dataset.data.household["household_id"].tolist() == [1]

            managed_ds, _ = scope_native_history(native_ds, strat)
            assert managed_ds.datasets[2026].household["household_id"].tolist() == [1]


def test_us_round65_coarse_county_calculate_household():
    """Round 65 P0 #8: pe.us.calculate_household keeps county-only CT 09001 coarse ($23,844 vs $27,132 explicit block)."""
    pytest.importorskip("policyengine_us")
    import policyengine_us

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from policyengine.tax_benefit_models.us.household import calculate_household

    res_coarse = calculate_household(
        year=2026,
        people=[
            {"age": 35, "employment_income": 10_000, "pre_subsidy_rent": 40_000},
        ],
        household={"county_fips": "09001", "bedrooms": 2},
        spm_unit={"spm_unit_tenure_type": "RENTER"},
        extra_variables=["housing_assistance"],
    )
    assert res_coarse["spm_unit"]["housing_assistance"] == pytest.approx(
        23_844.0, abs=1.0
    )

    res_fine = calculate_household(
        year=2026,
        people=[
            {"age": 35, "employment_income": 10_000, "pre_subsidy_rent": 40_000},
        ],
        household={"block_geoid": "090010101011000", "bedrooms": 2},
        spm_unit={"spm_unit_tenure_type": "RENTER"},
        extra_variables=["housing_assistance"],
    )
    assert res_fine["spm_unit"]["housing_assistance"] == pytest.approx(
        27_132.0, abs=1.0
    )


def test_round66_us_sentinel_precision_and_uk_intervening_move(monkeypatch, tmp_path):
    """Round 66 P0 #4b (US sentinel precision) and P0 #8 (UK intervening-year move in create_datasets)."""
    import pandas as pd

    pytest.importorskip("policyengine_us")
    import policyengine_us

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from policyengine.tax_benefit_models.us.household import calculate_household

    # P0 #4b: Sentinel non-coarse keys (zip_code="UNKNOWN", cbsa_code="00000") keep CT county-only coarse ($23,844).
    for extra in ({"zip_code": "UNKNOWN"}, {"cbsa_code": "00000"}):
        res_sent = calculate_household(
            year=2026,
            people=[
                {"age": 35, "employment_income": 10_000, "pre_subsidy_rent": 40_000},
            ],
            household={"county_fips": "09001", "bedrooms": 2, **extra},
            spm_unit={"spm_unit_tenure_type": "RENTER"},
            extra_variables=["housing_assistance"],
        )
        assert res_sent["spm_unit"]["housing_assistance"] == pytest.approx(
            23_844.0, abs=1.0
        )

    # P0 #8: UK create_datasets preserves intervening 2025 OA move when 2026 OA is blank.
    pytest.importorskip("policyengine_uk")
    import policyengine_uk
    from policyengine_uk.data.dataset_schema import (
        UKMultiYearDataset,
        UKSingleYearDataset,
    )

    if "oa_code" not in policyengine_uk.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-uk with OA geography spine")

    from types import SimpleNamespace

    from policyengine.core import RowFilterStrategy, Simulation

    try:
        from policyengine.tax_benefit_models.uk import datasets as uk_datasets_mod
        from policyengine.tax_benefit_models.uk.model import uk_latest
    except ValueError:
        import sys

        from policyengine.provenance import manifest as manifest_mod
        from policyengine.tax_benefit_models.common import (
            model_version as model_version_mod,
        )

        monkeypatch.setattr(
            manifest_mod,
            "certify_data_release_compatibility",
            lambda *a, **kw: None,
        )
        monkeypatch.setattr(
            model_version_mod,
            "certify_data_release_compatibility",
            lambda *a, **kw: None,
        )
        for mod_name in list(sys.modules):
            if mod_name.startswith("policyengine.tax_benefit_models.uk"):
                sys.modules.pop(mod_name, None)
        from policyengine.tax_benefit_models.uk import datasets as uk_datasets_mod
        from policyengine.tax_benefit_models.uk.model import uk_latest

    def _mk_uk(year: int, oas: list[str]) -> UKSingleYearDataset:
        return UKSingleYearDataset(
            fiscal_year=year,
            person=pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_benunit_id": [1, 2],
                    "person_household_id": [1, 2],
                    "age": [35, 35],
                    "employment_income": [30_000.0, 30_000.0],
                }
            ),
            benunit=pd.DataFrame({"benunit_id": [1, 2]}),
            household=pd.DataFrame(
                {
                    "household_id": [1, 2],
                    "household_weight": [1.0, 1.0],
                    "council_tax": [1_500.0, 1_500.0],
                    "rent": [0.0, 0.0],
                    "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
                    "oa_code": oas,
                }
            ),
        )

    multi_ds = UKMultiYearDataset(
        datasets=[
            _mk_uk(2024, ["E00000001", "S00141165"]),
            _mk_uk(2025, ["S00141165", "E00000001"]),
            _mk_uk(2026, ["", ""]),
        ]
    )
    orig_ms = policyengine_uk.Microsimulation
    with monkeypatch.context() as m:
        m.setattr(
            uk_datasets_mod,
            "materialize_dataset",
            lambda *a, **kw: SimpleNamespace(name="r66_swap", path="in_memory"),
        )
        m.setattr(
            policyengine_uk,
            "Microsimulation",
            lambda dataset=None, **kw: orig_ms(dataset=multi_ds, **kw),
        )
        m.setattr(
            uk_datasets_mod.PolicyEngineUKDataset,
            "save",
            lambda self: None,
        )

        exported = uk_datasets_mod.create_datasets(
            datasets=["r66_swap"],
            years=[2026],
            data_folder=str(tmp_path),
        )
    ds_2026 = exported["r66_swap_2026"]
    assert ds_2026.data.household["oa_code"].tolist() == ["S00141165", "E00000001"]

    sim_scoped = Simulation(
        dataset=ds_2026,
        tax_benefit_model_version=uk_latest,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    sim_scoped.ensure()
    assert sim_scoped.output_dataset.data.household["household_id"].tolist() == [1]


def test_round67_mixed_format_county_filter(monkeypatch):
    """Round 67 P0 #10: Mixed numeric/string county_fips filter ([6037, '06073'] and 6037) matches both wrapper and managed scoping."""
    import pandas as pd

    pytest.importorskip("policyengine_us")
    import policyengine_us
    from microdf import MicroDataFrame
    from policyengine_us.data.dataset_schema import (
        USMultiYearDataset,
        USSingleYearDataset,
    )

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from policyengine.core import RowFilterStrategy, Simulation
    from policyengine.core.spm import SPMSelection
    from policyengine.tax_benefit_models.us import PolicyEngineUSDataset, USYearData
    from policyengine.tax_benefit_models.us.managed_scope import scope_native_history
    from policyengine.tax_benefit_models.us.model import us_latest

    try:
        us_latest.require_data_certification()
    except ValueError:
        from types import SimpleNamespace

        from policyengine.tax_benefit_models.common import (
            model_version as model_version_mod,
        )

        monkeypatch.setattr(
            model_version_mod,
            "certify_data_release_compatibility",
            lambda *a, **kw: SimpleNamespace(
                compatibility_basis="exact_build_model_version"
            ),
        )

    tables = {
        "person": MicroDataFrame(
            {
                "person_id": [1, 2],
                "person_household_id": [1, 2],
                "person_tax_unit_id": [1, 2],
                "person_family_id": [1, 2],
                "person_spm_unit_id": [1, 2],
                "person_marital_unit_id": [1, 2],
                "age": [35, 35],
                "person_weight": [1.0, 1.0],
            },
            weights="person_weight",
        ),
        "household": MicroDataFrame(
            {
                "household_id": [1, 2],
                "household_weight": [1.0, 1.0],
                "county_fips": [6037, 6073],
            },
            weights="household_weight",
        ),
        "tax_unit": MicroDataFrame(
            {"tax_unit_id": [1, 2], "tax_unit_weight": [1.0, 1.0]},
            weights="tax_unit_weight",
        ),
        "family": MicroDataFrame(
            {"family_id": [1, 2], "family_weight": [1.0, 1.0]},
            weights="family_weight",
        ),
        "spm_unit": MicroDataFrame(
            {"spm_unit_id": [1, 2], "spm_unit_weight": [1.0, 1.0]},
            weights="spm_unit_weight",
        ),
        "marital_unit": MicroDataFrame(
            {"marital_unit_id": [1, 2], "marital_unit_weight": [1.0, 1.0]},
            weights="marital_unit_weight",
        ),
    }
    ds = PolicyEngineUSDataset(
        name="r67_mixed_county_filter",
        description="Round 67 mixed numeric/string county_fips filter",
        year=2026,
        data=USYearData(**tables),
    )
    native_ds = USMultiYearDataset(
        datasets=[
            USSingleYearDataset(
                time_period=2026,
                **{k: pd.DataFrame(v) for k, v in tables.items()},
            )
        ]
    )

    for filter_val, expected_ids in (([6037, "06073"], [1, 2]), (6037, [1])):
        strat = RowFilterStrategy(
            variable_name="county_fips", variable_value=filter_val
        )
        sim = Simulation(
            dataset=ds,
            tax_benefit_model_version=us_latest,
            scoping_strategy=strat,
            spm=SPMSelection(geography_kind="national"),
        )
        sim.ensure()
        assert (
            sim.output_dataset.data.household["household_id"].tolist() == expected_ids
        )

        managed_ds, _ = scope_native_history(native_ds, strat)
        assert (
            managed_ds.datasets[2026].household["household_id"].tolist() == expected_ids
        )


def test_round68_state_qualified_puma_scoping():
    """Round 68 P1 #4: 7-digit state-qualified PUMA filter matches block's state+PUMA in managed scoping."""
    import pandas as pd

    pytest.importorskip("policyengine_us")
    import policyengine_us
    from policyengine_us.data.dataset_schema import (
        USMultiYearDataset,
        USSingleYearDataset,
    )

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from policyengine.core import RowFilterStrategy
    from policyengine.tax_benefit_models.us.managed_scope import scope_native_history

    native_ds = USMultiYearDataset(
        datasets=[
            USSingleYearDataset(
                time_period=2026,
                person=pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_tax_unit_id": [1, 2],
                        "person_family_id": [1, 2],
                        "person_spm_unit_id": [1, 2],
                        "person_marital_unit_id": [1, 2],
                        "age": [35, 35],
                    }
                ),
                household=pd.DataFrame(
                    {
                        "household_id": [1, 2],
                        "household_weight": [1.0, 1.0],
                        "block_geoid": ["240317012011000", "060371011101000"],
                        "puma": ["2401004", ""],
                    }
                ),
                tax_unit=pd.DataFrame({"tax_unit_id": [1, 2]}),
                family=pd.DataFrame({"family_id": [1, 2]}),
                spm_unit=pd.DataFrame({"spm_unit_id": [1, 2]}),
                marital_unit=pd.DataFrame({"marital_unit_id": [1, 2]}),
            )
        ]
    )
    strat = RowFilterStrategy(variable_name="puma", variable_value="2401004")
    managed_ds, _ = scope_native_history(native_ds, strat)
    assert managed_ds.datasets[2026].household["household_id"].tolist() == [1]


def test_round69_mixed_puma_scoping():
    """Round 69 P1 #7: Mixed 7-digit + 5-digit PUMA filters (list and RegionGroupStrategy) match both."""
    import pandas as pd

    pytest.importorskip("policyengine_us")
    import policyengine_us
    from policyengine_us.data.dataset_schema import (
        USMultiYearDataset,
        USSingleYearDataset,
    )

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from policyengine.core.scoping_strategy import (
        RegionGroupStrategy,
        RowFilterStrategy,
        normalize_enum_scoping_inputs,
    )
    from policyengine.tax_benefit_models.us.managed_scope import scope_native_history

    native_ds = USMultiYearDataset(
        datasets=[
            USSingleYearDataset(
                time_period=2026,
                person=pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_tax_unit_id": [1, 2],
                        "person_family_id": [1, 2],
                        "person_spm_unit_id": [1, 2],
                        "person_marital_unit_id": [1, 2],
                        "age": [35, 35],
                    }
                ),
                household=pd.DataFrame(
                    {
                        "household_id": [1, 2],
                        "household_weight": [1.0, 1.0],
                        "block_geoid": ["240317012011000", "060371011101000"],
                        "puma": ["01004", "03708"],
                    }
                ),
                tax_unit=pd.DataFrame({"tax_unit_id": [1, 2]}),
                family=pd.DataFrame({"family_id": [1, 2]}),
                spm_unit=pd.DataFrame({"spm_unit_id": [1, 2]}),
                marital_unit=pd.DataFrame({"marital_unit_id": [1, 2]}),
            )
        ]
    )
    strat_list = RowFilterStrategy(
        variable_name="puma", variable_value=["2401004", "03708"]
    )
    managed_list, _ = scope_native_history(native_ds, strat_list)
    assert managed_list.datasets[2026].household["household_id"].tolist() == [1, 2]

    strat_group = RegionGroupStrategy(
        members=[
            RowFilterStrategy(variable_name="puma", variable_value="2401004"),
            RowFilterStrategy(variable_name="puma", variable_value="03708"),
        ]
    )
    from microdf import MicroDataFrame

    us_sys = policyengine_us.CountryTaxBenefitSystem()
    hh_df = native_ds.datasets[2026].household.copy()
    hh_df["state_fips"] = [24, 6]
    norm_group, norm_hh = normalize_enum_scoping_inputs(strat_group, hh_df, us_sys)
    entity_data = {
        "person": MicroDataFrame(native_ds.datasets[2026].person),
        "household": MicroDataFrame(norm_hh, weights="household_weight"),
        "tax_unit": MicroDataFrame(native_ds.datasets[2026].tax_unit),
        "family": MicroDataFrame(native_ds.datasets[2026].family),
        "spm_unit": MicroDataFrame(native_ds.datasets[2026].spm_unit),
        "marital_unit": MicroDataFrame(native_ds.datasets[2026].marital_unit),
    }
    scoped_group = norm_group.apply(
        entity_data,
        ["household", "tax_unit", "family", "spm_unit", "marital_unit"],
        2026,
    )
    assert scoped_group["household"]["household_id"].tolist() == [1, 2]


def test_round71_numeric_county_suffix():
    """Round 71 P0 #2b: Numeric short county_fips=61 with state_code='NY' resolves cleanly to '36061'."""
    pytest.importorskip("policyengine_us")
    import policyengine_us

    if "block_geoid" not in policyengine_us.CountryTaxBenefitSystem().variables:
        pytest.skip("Requires policyengine-us with block geography spine")

    from policyengine.geography import resolve_household_geography

    out, resolved = resolve_household_geography(
        "us", {"state_code": "NY", "county_fips": 61}
    )
    assert resolved.attributes["county_fips"] == "36061"
    assert "county_fips" not in out
    assert out["block_geoid"].startswith("36061")
