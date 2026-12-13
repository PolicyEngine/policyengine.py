"""Axes helpers for household calculators."""

from __future__ import annotations

import operator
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

            if not axis_dict.get("period"):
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
    """Refuse two axes when Core would keep the values of only one.

    Core files each axis under the text of its period and then stores one
    array per variable and stored period. So axes that reach the same stored
    period need the same text, and a different person or other entity each.
    """
    from policyengine_core.periods import period  # needs no country model

    seen: dict[tuple[str, Any], list[tuple[str, str, int]]] = {}
    for g, group in enumerate(groups):
        for i, axis in enumerate(group):
            location = f"axes[{i}]" if flat else f"axes[{g}][{i}]"
            name = axis["name"]
            index = _entity_index(axis)
            axis_period = period(str(axis["period"]))
            if axis_period == period(str(year)):
                # The household's other inputs are filed under this text.
                axis["period"] = year
            text = str(axis["period"])

            definition = getattr(variables[name], "definition_period", None)
            stored: Any = [axis_period]
            if definition == "eternity":
                stored = ["always"]
            elif definition == "year" and axis_period.unit != "eternity":
                stored = range(axis_period.start.year, axis_period.stop.year + 1)

            for key in stored:
                others = seen.setdefault((name, key), [])
                for other, other_text, other_index in others:
                    if text != other_text:
                        raise ValueError(
                            f"{other} and {location} set '{name}' for periods "
                            f"{other_text} and {text}, but the model holds one "
                            "value for both. Give both axes the same period."
                        )
                    if index == other_index:
                        raise ValueError(
                            f"{other} and {location} both set '{name}' for period "
                            f"{text} at entity index {index}. Use only one axis "
                            "per input."
                        )
                others.append((location, text, index))


def _entity_index(axis: Mapping[str, Any]) -> int:
    """Which person, family or household an axis varies: the first by default."""
    index = axis.get("index")
    if index is None:
        return 0
    try:
        number = operator.index(index)
    except TypeError:
        number = -1
    if number < 0:
        raise ValueError(
            f"axis '{axis['name']}' 'index' must be a whole number from 0, "
            f"got {index!r}."
        )
    return number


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
