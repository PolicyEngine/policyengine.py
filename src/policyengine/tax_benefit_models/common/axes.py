"""Axes helpers for household calculators."""

from __future__ import annotations

from collections.abc import Mapping
from difflib import get_close_matches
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

            if axis_dict.get("period") is None:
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
    _check_targets(normalized, flat=not isinstance(axes[0], list))
    return normalized


def _check_targets(groups: list[list[dict[str, Any]]], *, flat: bool) -> None:
    """Give each axis Core's own period key and refuse two axes on one input.

    Core keeps the values of only one of them, without an error.
    """
    from policyengine_core.periods import period  # needs no country model

    seen: dict[tuple[str, str, int], str] = {}
    for g, group in enumerate(groups):
        for i, axis in enumerate(group):
            location = f"axes[{i}]" if flat else f"axes[{g}][{i}]"
            name = axis["name"]
            raw_period = str(axis["period"])
            period_key = str(period(raw_period))
            # Core files an axis under the period text it is given, so "2026" and
            # "year:2026" would be two entries, and one would replace the other.
            if raw_period != period_key:
                axis["period"] = period_key
            index = axis.get("index")
            if index is None:
                index = 0  # Core starts at the first person or family.
            target = (name, period_key, index)
            if target in seen:
                raise ValueError(
                    f"{location} and {seen[target]} both set '{name}' "
                    f"for period {period_key} at entity index {index}. "
                    "Use only one axis per input."
                )
            seen[target] = location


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
