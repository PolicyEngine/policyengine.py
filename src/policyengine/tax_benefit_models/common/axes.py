"""Axes helpers for household calculators."""

from __future__ import annotations

import operator
from collections.abc import Mapping
from difflib import get_close_matches
from itertools import combinations
from typing import Any, Optional

from policyengine.core.tax_benefit_model_version import TaxBenefitModelVersion


def normalize_axes(
    *,
    axes: Optional[list[Any]],
    year: int,
    model_version: TaxBenefitModelVersion,
) -> Optional[list[list[dict[str, Any]]]]:
    """Validate and periodise household-calculator axes.

    The country packages expect the lower-level OpenFisca/PolicyEngine Core
    shape: ``[[{"name": ..., "min": ..., "max": ..., "count": ...}]]``.
    For convenience, callers may also pass a flat list of axis dictionaries.
    Missing ``period`` values default to the household calculator's ``year``.
    """
    if axes is None:
        return None
    if not isinstance(axes, list) or not axes:
        raise ValueError("axes must be a non-empty list of axis dictionaries.")

    axis_groups = axes if isinstance(axes[0], list) else [axes]
    normalized: list[list[dict[str, Any]]] = []
    variables_by_name = model_version.variables_by_name

    for group in axis_groups:
        if not isinstance(group, list) or not group:
            raise ValueError("each axes group must be a non-empty list.")

        normalized_group: list[dict[str, Any]] = []
        for axis in group:
            if not isinstance(axis, Mapping):
                raise ValueError("each axis must be a dictionary.")

            axis_dict = dict(axis)
            name = axis_dict.get("name")
            if not isinstance(name, str):
                raise ValueError("each axis must include a string 'name'.")
            if name not in variables_by_name:
                suggestions = get_close_matches(
                    name, list(variables_by_name), n=1, cutoff=0.7
                )
                suggestion = (
                    f" (did you mean '{suggestions[0]}'?)" if suggestions else ""
                )
                raise ValueError(
                    f"axis variable '{name}' is not defined on "
                    f"{model_version.model.id} {model_version.version}{suggestion}"
                )

            for required_key in ("min", "max", "count"):
                if required_key not in axis_dict:
                    raise ValueError(f"axis '{name}' must include '{required_key}'.")

            count = axis_dict["count"]
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ValueError(
                    f"axis '{name}' 'count' must be a positive integer, got {count!r}."
                )
            for bound_key in ("min", "max"):
                bound = axis_dict[bound_key]
                if isinstance(bound, bool) or not isinstance(bound, (int, float)):
                    raise ValueError(
                        f"axis '{name}' '{bound_key}' must be a number, got {bound!r}."
                    )

            if axis_dict.get("period") in (None, ""):
                axis_dict["period"] = year
            normalized_group.append(axis_dict)

        counts = {axis["count"] for axis in normalized_group}
        if len(counts) > 1:
            names = ", ".join(f"'{axis['name']}'" for axis in normalized_group)
            raise ValueError(
                "axes in the same group vary in lockstep and must share "
                f"'count'; got {sorted(counts)} across {names}. Use nested "
                "groups ([[axis_a], [axis_b]]) for independent sweeps."
            )

        normalized.append(normalized_group)

    # Last, so an invalid axis gets its own error first.
    _check_inputs(
        normalized,
        year=year,
        variables=variables_by_name,
        flat=not isinstance(axes[0], list),
    )
    return normalized


def _check_inputs(
    groups: list[list[dict[str, Any]]],
    *,
    year: int,
    variables: Mapping[str, Any],
    flat: bool,
) -> None:
    """Refuse two axes on one input where the model could keep only one.

    The model files an axis under the text of its period, then may spread its
    values over shorter periods or combine them into longer ones. So two axes
    on a variable need the same period, and a different person or other entity
    each, or periods that don't overlap.
    """
    from policyengine_core.periods import period  # needs no country model

    by_name: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for g, group in enumerate(groups):
        for i, axis in enumerate(group):
            if period(str(axis["period"])) == period(str(year)):
                # The household's other inputs are filed under this text.
                axis["period"] = year
            if axis.get("index") is not None:
                axis["index"] = _entity_index(axis)
            location = f"axes[{i}]" if flat else f"axes[{g}][{i}]"
            by_name.setdefault(axis["name"], []).append((location, axis))

    for name, located in by_name.items():
        definition = getattr(variables[name], "definition_period", None)
        for (first, a), (second, b) in combinations(located, 2):
            a_period, b_period = str(a["period"]), str(b["period"])
            index = a.get("index") or 0
            if a_period == b_period and index == (b.get("index") or 0):
                raise ValueError(
                    f"{first} and {second} both set '{name}' for period "
                    f"{a_period} at entity index {index}. Use only one axis per "
                    "input."
                )
            if a_period != b_period and _overlap(
                period(a_period), period(b_period), definition
            ):
                raise ValueError(
                    f"{first} and {second} set '{name}' for periods {a_period} "
                    f"and {b_period}, which overlap, so the model could use only "
                    "one of them. Give both axes the same period."
                )


def _overlap(a: Any, b: Any, definition: Optional[str]) -> bool:
    """Whether two periods share a year, month or day, whichever the variable
    is defined for. A permanent variable has one value for all time."""
    if "eternity" in (definition, a.unit, b.unit):
        return True
    parts = {"year": 1, "month": 2}.get(definition, 3)  # of (year, month, day)
    return a.start[:parts] <= b.stop[:parts] and b.start[:parts] <= a.stop[:parts]


def _entity_index(axis: Mapping[str, Any]) -> int:
    """The position of the person or other entity an axis varies."""
    try:
        index = operator.index(axis["index"])
    except TypeError:
        index = -1
    if index < 0:
        raise ValueError(
            f"axis '{axis['name']}' 'index' must be a whole number from 0, "
            f"got {axis['index']!r}."
        )
    return index


def values_for_entity(
    values: list[Any],
    *,
    entity_index: int,
    entity_count: int,
    axes_active: bool,
):
    """Return scalar or axis-series values for one entity member."""
    if not axes_active:
        return values[entity_index]
    return values[entity_index::entity_count]
