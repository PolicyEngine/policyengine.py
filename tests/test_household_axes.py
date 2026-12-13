"""Input identity and grid order for household axes."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from policyengine.tax_benefit_models.common import normalize_axes


def _axis(**overrides):
    return {
        "name": "employment_income",
        "min": 0,
        "max": 10000,
        "count": 2,
        **overrides,
    }


def _normalize(axes):
    model = SimpleNamespace(variables_by_name={"employment_income": None, "age": None})
    return normalize_axes(axes=axes, year=2026, model_version=model)


@pytest.mark.parametrize("period", [2026, "2026", "year:2026", None])
@pytest.mark.parametrize("layout", ["flat", "parallel", "grid"])
def test_duplicate_input(layout, period):
    a = _axis()
    b = _axis(min=20000, max=30000, index=0, period=period)
    axes, locations = {
        "flat": ([a, b], ("axes[0]", "axes[1]")),
        "parallel": ([[a, b]], ("axes[0][0]", "axes[0][1]")),
        "grid": ([[a], [b]], ("axes[0][0]", "axes[1][0]")),
    }[layout]
    before = deepcopy(axes)
    with pytest.raises(ValueError) as exc:
        _normalize(axes)
    for detail in (*locations, "employment_income", "2026", "entity index 0"):
        assert detail in str(exc.value)
    assert axes == before


def test_distinct_inputs_and_caller_dictionaries():
    axes = [_axis(), _axis(index=1), _axis(period=2027), _axis(name="age")]
    before = deepcopy(axes)
    assert _normalize(axes) == [[{"period": 2026, **axis} for axis in before]]
    assert axes == before


def test_equivalent_period_keys_for_different_people():
    axes = [_axis(), _axis(index=1, period="year:2026")]
    before = deepcopy(axes)
    group = _normalize(axes)[0]
    assert [str(axis["period"]) for axis in group] == ["2026", "2026"]
    assert axes == before


def test_existing_errors_take_precedence():
    with pytest.raises(ValueError, match="must share 'count'"):
        _normalize([_axis(), _axis(count=3)])
    with pytest.raises(ValueError, match="positive integer"):
        _normalize([[_axis(), _axis()], [_axis(count=0)]])


def test_two_person_grid_matches_independent_calculations():
    import policyengine as pe

    def calculate(first, second, axes=None):
        return pe.us.calculate_household(
            people=[
                {"age": 35, "employment_income": first, "is_tax_unit_head": True},
                {"age": 36, "employment_income": second},
            ],
            tax_unit={"filing_status": "JOINT"},
            household={"state_code": "CA"},
            year=2026,
            axes=axes,
            spm={"geography_kind": "national"},
        )

    second = _axis(index=1, min=20000, max=30000, period="year:2026")
    grid = calculate(0, 0, [[_axis()], [second]])
    points = [calculate(x, y) for y in (20000, 30000) for x in (0, 10000)]
    for i in (0, 1):
        assert grid.person[i].employment_income == [
            point.person[i].employment_income for point in points
        ]
    assert grid.tax_unit.income_tax == pytest.approx(
        [point.tax_unit.income_tax for point in points], abs=0.01
    )
