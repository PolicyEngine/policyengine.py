"""Byte-level snapshot regression test for MicrosimulationModelVersion extraction.

These tests freeze the exact numeric outputs of both the US and UK household
calculators across a representative set of cases. The intent is to make the
base-class extraction (PR F) fail loudly if any country-specific behaviour
drifts during the refactor.

Snapshots live in ``tests/fixtures/household_calculator_snapshots/``. To refresh
them, run with ``PE_UPDATE_SNAPSHOTS=1`` set. Do **not** refresh them as part
of a refactor meant to be behaviour-preserving.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest

SNAPSHOT_DIR = Path(__file__).parent / "fixtures" / "household_calculator_snapshots"
UPDATE = os.environ.get("PE_UPDATE_SNAPSHOTS") == "1"


def _flatten(prefix: str, value, out: dict[str, float]) -> None:
    """Flatten a nested ``HouseholdResult`` into ``"path.name" -> scalar``."""
    if isinstance(value, list):
        for idx, item in enumerate(value):
            _flatten(f"{prefix}[{idx}]", item, out)
        return
    if isinstance(value, dict):
        for key, sub in value.items():
            new_prefix = f"{prefix}.{key}" if prefix else str(key)
            _flatten(new_prefix, sub, out)
        return
    if isinstance(value, bool):
        out[prefix] = float(value)
    elif isinstance(value, (int, float)):
        out[prefix] = float(value)
    else:
        out[prefix] = str(value)


def _round(value, places: int = 2):
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return round(value, places)
    return value


def _check_snapshot(name: str, data: dict) -> None:
    path = SNAPSHOT_DIR / f"{name}.json"
    rounded = {k: _round(v) for k, v in sorted(data.items())}

    if UPDATE or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rounded, indent=2, sort_keys=True) + "\n")
        if not UPDATE:
            pytest.skip(f"Created missing snapshot {path.name}; re-run to verify")
        return

    expected = json.loads(path.read_text())
    diffs = []
    all_keys = set(expected) | set(rounded)
    for key in sorted(all_keys):
        if key not in expected:
            diffs.append(f"  new key: {key}={rounded[key]!r}")
        elif key not in rounded:
            diffs.append(f"  removed key: {key}={expected[key]!r}")
        elif expected[key] != rounded[key]:
            diffs.append(f"  {key}: expected {expected[key]!r}, got {rounded[key]!r}")
    assert not diffs, f"Snapshot {name} drift:\n" + "\n".join(diffs[:40])


# US cases -------------------------------------------------------------------


US_CASES = {
    "us_single_adult_no_income": dict(
        people=[{"age": 35}],
        tax_unit={"filing_status": "SINGLE"},
        year=2026,
    ),
    "us_single_adult_employment_income": dict(
        people=[{"age": 35, "employment_income": 60_000}],
        tax_unit={"filing_status": "SINGLE"},
        year=2026,
    ),
    "us_single_parent_one_child": dict(
        people=[
            {"age": 32, "employment_income": 40_000},
            {"age": 5},
        ],
        tax_unit={"filing_status": "HEAD_OF_HOUSEHOLD"},
        year=2026,
    ),
    "us_married_two_kids_high_income": dict(
        people=[
            {"age": 42, "employment_income": 150_000},
            {"age": 40, "employment_income": 90_000},
            {"age": 8},
            {"age": 3},
        ],
        tax_unit={"filing_status": "JOINT"},
        year=2026,
    ),
}


@pytest.mark.parametrize("case_name", sorted(US_CASES))
def test_us_household_snapshot(case_name: str) -> None:
    pytest.importorskip("policyengine_us")
    import policyengine as pe

    kwargs = US_CASES[case_name]
    result = pe.us.calculate_household(**kwargs, spm={"geography_kind": "national"})
    out: dict[str, float] = {}
    # Provenance is an additive receipt tested in test_spm_household.py; keep
    # this historical snapshot focused on its existing numeric output contract.
    values = result.to_dict()
    values.pop("provenance", None)
    _flatten("", values, out)
    _check_snapshot(case_name, out)


def test_snap_work_requirement_inputs_drive_the_no_income_case() -> None:
    """Pin why ``us_single_adult_no_income`` reports one month of SNAP.

    A childless 35-year-old with no income is an ABAWD subject to the SNAP
    time limit, and the case supplies no hours. Two country changes decide the
    result: ``weekly_hours_worked_before_lsr`` now defaults to 0 rather than
    40, so an omitted-hours household fails the 20-hour test; and California's
    statewide ABAWD waiver runs only through 2026-01-31. The unit is therefore
    exempt in January 2026 and time-limited from February, giving one eligible
    month rather than a broken annualization — the twelve-month sum is intact,
    as the hours-supplied comparison here shows.

    This is the mechanism behind the snapshot's SNAP figure, so it is pinned
    separately: if the hours default or the waiver modelling moves, this fails
    with the reason rather than leaving an unexplained number in a fixture.
    """
    pytest.importorskip("policyengine_us")
    from policyengine_us import Simulation

    def situation(hours: float | None) -> dict:
        person: dict = {"age": {"2026": 35}}
        if hours is not None:
            person["weekly_hours_worked_before_lsr"] = {"2026": hours}
        return {
            "people": {"you": person},
            "spm_units": {"sp": {"members": ["you"]}},
            "tax_units": {"tu": {"members": ["you"]}},
            "families": {"f": {"members": ["you"]}},
            "marital_units": {"mu": {"members": ["you"]}},
            "households": {"hh": {"members": ["you"], "state_code": {"2026": "CA"}}},
        }

    omitted = Simulation(situation=situation(None))
    assert omitted.calculate("snap", 2026)[0] == pytest.approx(298.00, abs=0.01)
    # Exempt only while the California statewide waiver is in force.
    assert bool(omitted.calculate("is_snap_abawd_exempt", "2026-01")[0]) is True
    assert bool(omitted.calculate("is_snap_abawd_exempt", "2026-02")[0]) is False
    assert omitted.calculate("snap", "2026-01")[0] == pytest.approx(298.00, abs=0.01)
    assert omitted.calculate("snap", "2026-02")[0] == pytest.approx(0.0, abs=0.01)

    # Supplying hours satisfies the work requirement, and the same model then
    # returns a full, correctly uprated twelve months: nine at the 298.00
    # allotment plus three at the October 2026 rate of 306.00.
    working = Simulation(situation=situation(40))
    assert working.calculate("snap", 2026)[0] == pytest.approx(3600.00, abs=0.01)


# UK cases -------------------------------------------------------------------


UK_CASES = {
    "uk_single_adult_no_income": dict(
        people=[{"age": 35}],
        year=2026,
    ),
    "uk_single_adult_employment_income": dict(
        people=[{"age": 35, "employment_income": 30_000}],
        year=2026,
    ),
    "uk_single_parent_one_child": dict(
        people=[
            {"age": 32, "employment_income": 25_000},
            {"age": 5},
        ],
        year=2026,
    ),
    "uk_couple_two_kids": dict(
        people=[
            {"age": 42, "employment_income": 55_000},
            {"age": 40, "employment_income": 35_000},
            {"age": 8},
            {"age": 3},
        ],
        year=2026,
    ),
}


@pytest.mark.parametrize("case_name", sorted(UK_CASES))
def test_uk_household_snapshot(case_name: str) -> None:
    pytest.importorskip("policyengine_uk")
    import policyengine as pe

    kwargs = UK_CASES[case_name]
    result = pe.uk.calculate_household(**kwargs)
    out: dict[str, float] = {}
    # Provenance (the capital gains response record) is tested in
    # test_uk_cgt_responses.py; keep this snapshot to the numeric output.
    values = result.to_dict()
    values.pop("provenance", None)
    _flatten("", values, out)
    _check_snapshot(case_name, out)


# Model-version metadata snapshots -------------------------------------------


def test_us_model_version_surface() -> None:
    """Freeze the exposed surface of ``us_latest`` (variables, parameters).

    If the base-class extraction accidentally changes how variables or
    parameters are loaded from ``policyengine_us.system``, these counts will
    drift. The snapshot intentionally rounds to stable aggregates rather than
    dumping the full variable list so that unrelated upstream releases don't
    churn the snapshot file.
    """
    pytest.importorskip("policyengine_us")
    from policyengine.tax_benefit_models.us import us_latest

    surface = {
        "country_id": us_latest.release_manifest.country_id,
        "model_package_name": us_latest.model_package.name,
        "data_package_name": us_latest.data_package.name,
        "has_region_registry": us_latest.region_registry is not None,
        "region_registry_country": us_latest.region_registry.country_id,
        "num_variables_bucketed_100s": len(us_latest.variables) // 100,
        "num_parameters_bucketed_100s": len(us_latest.parameters) // 100,
        "has_employment_income": any(
            v.name == "employment_income" for v in us_latest.variables
        ),
        "has_income_tax": any(v.name == "income_tax" for v in us_latest.variables),
    }
    _check_snapshot("us_model_surface", surface)


def test_uk_model_version_surface() -> None:
    pytest.importorskip("policyengine_uk")
    from policyengine.tax_benefit_models.uk import uk_latest

    surface = {
        "country_id": uk_latest.release_manifest.country_id,
        "model_package_name": uk_latest.model_package.name,
        "data_package_name": uk_latest.data_package.name,
        "has_region_registry": uk_latest.region_registry is not None,
        "region_registry_country": uk_latest.region_registry.country_id,
        "num_variables_bucketed_100s": len(uk_latest.variables) // 100,
        "num_parameters_bucketed_100s": len(uk_latest.parameters) // 100,
        "has_employment_income": any(
            v.name == "employment_income" for v in uk_latest.variables
        ),
        "has_income_tax": any(v.name == "income_tax" for v in uk_latest.variables),
    }
    _check_snapshot("uk_model_surface", surface)
