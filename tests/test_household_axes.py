"""Two household axes that set the same input, and grid order."""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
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


def _normalize(axes, year=2026):
    """The normalised axes, after checking the caller's own are left alone."""
    before = deepcopy(axes)
    model = SimpleNamespace(
        variables_by_name={"employment_income": None, "age": None, "snap": None}
    )
    try:
        return normalize_axes(axes=axes, year=year, model_version=model)
    finally:
        assert axes == before


@pytest.mark.parametrize("layout", ["flat", "parallel", "grid"])
def test_two_axes_on_one_input_are_refused(layout):
    a, b = _axis(), _axis(min=20000, max=30000)
    axes, locations = {
        "flat": ([a, b], "axes[0] and axes[1]"),
        "parallel": ([[a, b]], "axes[0][0] and axes[0][1]"),
        "grid": ([[a], [b]], "axes[0][0] and axes[1][0]"),
    }[layout]
    with pytest.raises(ValueError) as exc:
        _normalize(axes)
    assert str(exc.value) == (
        f"{locations} both set 'employment_income' for period 2026 at entity "
        "index 0. Use only one axis per input."
    )


@pytest.mark.parametrize(
    "first, second",
    [
        ({}, {"index": 0}),
        ({}, {"index": None}),
        ({"index": 1}, {"index": np.int64(1)}),
        ({}, {"period": 2026}),
        ({}, {"period": "2026"}),
        ({}, {"period": "year:2026"}),
        ({}, {"period": None}),
        ({"period": "2027-01"}, {"period": "month:2027-01"}),
        ({"period": "2027"}, {"period": "month:2027-01:12"}),
    ],
)
def test_one_input_written_two_ways_is_refused(first, second):
    for a, b in ((first, second), (second, first)):
        with pytest.raises(ValueError, match="Use only one axis per input"):
            _normalize([[_axis(**a)], [_axis(**b)]])


def test_three_axes_name_the_two_that_clash():
    with pytest.raises(ValueError, match=r"axes\[1\] and axes\[2\]"):
        _normalize([_axis(), _axis(index=1), _axis(index=1)])


def test_axes_on_different_inputs_pass_unchanged():
    axes = [
        _axis(period=2026),
        _axis(period="year:2026", index=1),
        _axis(period=2027),
        _axis(name="age", period=2026),
        _axis(name="snap", period="2026-01"),
        _axis(name="snap", period="2026-02"),
        _axis(name="snap", period="not a period"),
    ]
    assert _normalize(axes) == [axes]
    assert _normalize([[axis] for axis in axes]) == [[axis] for axis in axes]


@pytest.mark.parametrize("missing", [{}, {"period": None}, {"period": ""}])
def test_a_missing_period_is_the_calculators_year(missing):
    assert _normalize([_axis(**missing)], year=2025) == [[_axis(period=2025)]]
    different = [[_axis(**missing)], [_axis(period=2025)]]
    assert _normalize(different) == [[_axis(period=2026)], [_axis(period=2025)]]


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

    second = _axis(index=1, min=20000, max=30000)
    grid = calculate(0, 0, [[_axis()], [second]])
    points = [calculate(x, y) for y in (20000, 30000) for x in (0, 10000)]
    for i in (0, 1):
        assert grid.person[i].employment_income == [
            point.person[i].employment_income for point in points
        ]
    assert grid.tax_unit.income_tax == pytest.approx(
        [point.tax_unit.income_tax for point in points], abs=0.01
    )
