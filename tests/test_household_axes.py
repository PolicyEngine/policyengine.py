"""Household axes that would reach the same input, and grid order."""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest

from policyengine.tax_benefit_models.common import normalize_axes

VARIABLES = {
    "employment_income": "year",
    "age": "year",
    "snap": "month",
    "is_household_head": "eternity",
}


def _axis(**overrides):
    return {
        "name": "employment_income",
        "min": 0,
        "max": 10000,
        "count": 2,
        **overrides,
    }


def _normalize(axes, year=2026):
    """The normalised axes, after checking the caller's own are left alone."""
    before = deepcopy(axes)
    model = SimpleNamespace(
        variables_by_name={
            name: SimpleNamespace(definition_period=unit)
            for name, unit in VARIABLES.items()
        }
    )
    try:
        return normalize_axes(axes=axes, year=year, model_version=model)
    finally:
        assert axes == before


@pytest.mark.parametrize("period", [2026, "2026", "year:2026", "", None])
@pytest.mark.parametrize("layout", ["flat", "parallel", "grid"])
def test_two_axes_on_one_input_are_refused(layout, period):
    a = _axis()
    b = _axis(min=20000, max=30000, index=0, period=period)
    axes, locations = {
        "flat": ([a, b], ("axes[0]", "axes[1]")),
        "parallel": ([[a, b]], ("axes[0][0]", "axes[0][1]")),
        "grid": ([[a], [b]], ("axes[0][0]", "axes[1][0]")),
    }[layout]
    with pytest.raises(ValueError) as exc:
        _normalize(axes)
    for detail in (*locations, "employment_income", "2026", "entity index 0"):
        assert detail in str(exc.value)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "name, first, second",
    [
        ("is_household_head", 2026, 2027),
        ("employment_income", "2026-01", 2026),
        ("employment_income", "2026-01", "2026-02"),
        ("employment_income", "year:2026:2", 2027),
        ("employment_income", 2027, "year:2027"),
        ("snap", "2026-01", "month:2026-01"),
        ("snap", "2026-01-01", "2026-01"),
        ("snap", "2026-01-01", "2026-01-31"),
        ("snap", "2026-12", 2026),
        ("snap", "month:2026-01:12", 2026),
    ],
)
def test_two_periods_that_overlap_are_refused(name, first, second, index):
    for a, b in ((first, second), (second, first)):
        axes = [_axis(name=name, period=a), _axis(name=name, period=b, index=index)]
        with pytest.raises(ValueError, match="Give both axes the same period"):
            _normalize(axes)


@pytest.mark.parametrize("year", [2025, 2026])
@pytest.mark.parametrize("period", ["{}", "year:{}", "", None])
def test_the_calculators_year_is_written_one_way(year, period):
    written = period and period.format(year)
    axes = [_axis(), _axis(index=1, period=written)]
    assert [axis["period"] for axis in _normalize(axes, year)[0]] == [year, year]


def test_axes_on_different_inputs_pass_unchanged():
    axes = [
        _axis(period=2026),
        _axis(index=1, period=2026),
        _axis(period=2027),
        _axis(name="age", period=2026),
        _axis(name="snap", period="2026-01"),
        _axis(name="snap", period="2026-01", index=1),
        _axis(name="snap", period="2026-02"),
        _axis(name="snap", period=2027),
        _axis(name="is_household_head", period=2027),
        _axis(name="is_household_head", period=2027, index=1),
    ]
    assert _normalize(axes) == [axes]


@pytest.mark.parametrize(
    "period",
    ["year:2026-01-15", "month:2026-01:2", "year:2026-03", "day:9999-12-01:32"],
)
def test_other_periods_reach_the_model_as_written(period):
    assert _normalize([_axis(period=period)])[0][0]["period"] == period


@pytest.mark.parametrize("period", [False, 0, [], {}, "next year"])
def test_a_period_the_model_cannot_read_is_refused(period):
    with pytest.raises(ValueError):
        _normalize([_axis(period=period)])


def test_index_counts_from_zero():
    with pytest.raises(ValueError, match="entity index 0"):
        _normalize([_axis(), _axis(index=np.array(0))])
    index = _normalize([_axis(index=np.int64(1))])[0][0]["index"]
    assert type(index) is int and index == 1
    for index in (-1, 1.5, "0"):
        with pytest.raises(ValueError, match="'index' must be a whole number from 0"):
            _normalize([_axis(index=index)])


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

    # One axis leaves the other person's own input alone.
    single = calculate(0, 5000, [_axis(period="year:2026")])
    assert single.person[0].employment_income == [0, 10000]
    assert single.person[1].employment_income == [5000, 5000]
