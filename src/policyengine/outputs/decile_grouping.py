"""Shared weighted grouping for decile-based outputs."""

from collections.abc import Iterator
from itertools import accumulate
from operator import index, mul
from typing import Any, Optional

import numpy as np
import pandas as pd


def _validate_nonnegative_finite(values: np.ndarray, *, name: str) -> None:
    """Require finite, non-negative values used as survey weights."""
    if not np.all(np.isfinite(values)):
        raise ValueError(f"{name} must contain only finite values")
    if np.any(values < 0):
        raise ValueError(f"{name} must not contain negative values")


def _get_analysis_weight(
    baseline_data: Any,
    *,
    entity: str,
) -> np.ndarray:
    """Return validated entity survey weights."""
    weight_variable = f"{entity}_weight"
    if weight_variable not in baseline_data.columns:
        raise ValueError(
            f"Weighted quantile grouping requires '{weight_variable}' in "
            f"baseline output data for entity '{entity}'."
        )

    analysis_weight: np.ndarray = np.asarray(
        baseline_data[weight_variable],
        dtype=float,
    )
    _validate_nonnegative_finite(
        analysis_weight,
        name=weight_variable,
    )
    return analysis_weight


def _get_decile_weights(
    baseline_data: Any,
    *,
    entity: str,
) -> tuple[np.ndarray, np.ndarray]:
    """Return entity survey weights and effective population weights."""
    analysis_weight = _get_analysis_weight(
        baseline_data,
        entity=entity,
    )
    if entity != "household":
        return analysis_weight, analysis_weight.copy()

    multiplier_variable = "household_count_people"
    if multiplier_variable not in baseline_data.columns:
        raise ValueError(
            "Person-weighted household quantile grouping requires "
            "'household_count_people' in baseline output data."
        )

    people_count = np.asarray(
        baseline_data[multiplier_variable],
        dtype=float,
    )
    _validate_nonnegative_finite(
        people_count,
        name=multiplier_variable,
    )
    with np.errstate(over="ignore"):
        effective_weight = analysis_weight * people_count
    if not np.all(np.isfinite(effective_weight)):
        raise ValueError("Effective grouping weights must contain only finite values")
    return analysis_weight, effective_weight


def _integer_weight_units(weights: np.ndarray) -> Iterator[int]:
    # Every float is an exact fraction with a power-of-two denominator.
    # Express all weights in common units without rounding.
    float_weights: list[float] = weights.tolist()
    denominator = max(weight.as_integer_ratio()[1] for weight in float_weights)
    for weight in float_weights:
        numerator, divisor = weight.as_integer_ratio()
        yield numerator * (denominator // divisor)


def _weighted_quantile_groups(
    values: np.ndarray,
    weights: np.ndarray,
    quantiles: int,
    *,
    household_sizes: Optional[np.ndarray],
) -> np.ndarray:
    unique_values, tie_blocks = np.unique(values, return_inverse=True)
    block_weights = [0] * unique_values.size

    weight_units = _integer_weight_units(weights)
    if household_sizes is not None:
        # The common unit for the products is the product of the two units.
        weight_units = map(mul, weight_units, _integer_weight_units(household_sizes))
    for block, weight in zip(tie_blocks, weight_units):
        block_weights[block] += weight

    total = sum(block_weights)
    quantiles = index(quantiles)
    groups = np.fromiter(
        (
            max(1, (cumulative * quantiles + total - 1) // total)
            for cumulative in accumulate(block_weights)
        ),
        dtype=np.int64,
        count=len(block_weights),
    )
    return groups[tie_blocks]


def calculate_decile_groups(
    baseline_data: Any,
    ranking_values: Any,
    *,
    decile_variable: Optional[str],
    entity: str,
    quantiles: int,
    validated_effective_weight: Optional[np.ndarray] = None,
) -> pd.Series:
    """Return precomputed groups or weighted ranks of ``ranking_values``.

    Household income groups follow the convention used by both country
    packages: survey weights are multiplied by household size so that each
    decile represents an approximately equal number of people. Other entities
    use their entity survey weights without an additional multiplier. Negative
    ranking values are assigned ``-1`` and therefore excluded from reported
    groups, matching the country-package income-decile convention.

    Precomputed groups are returned unchanged. Callers that use values outside
    ``1..quantiles`` (including the conventional ``-1`` sentinel) can therefore
    intentionally exclude rows from reported groups. Shared analysis code can
    pass ``validated_effective_weight`` to supply the effective weights directly.
    When computed from household columns, grouping uses exact products of
    survey weights and household sizes. If all finite rankings carry zero weight,
    the nonnegative ones are assigned group 1.
    """

    if quantiles < 1:
        raise ValueError("quantiles must be at least 1")
    if decile_variable:
        return pd.Series(
            np.asarray(baseline_data[decile_variable]),
            index=baseline_data.index,
        )

    household_sizes = None
    if validated_effective_weight is None:
        ranking_weight, effective_weight = _get_decile_weights(
            baseline_data,
            entity=entity,
        )
        if entity == "household":
            household_sizes = np.asarray(
                baseline_data["household_count_people"], dtype=float
            )
    else:
        effective_weight = np.asarray(
            validated_effective_weight,
            dtype=float,
        )
        if len(effective_weight) != len(baseline_data):
            raise ValueError(
                "Effective grouping weights must align with baseline output data"
            )
        ranking_weight = effective_weight
    if not np.any(effective_weight > 0):
        raise ValueError("Effective grouping weights must have a positive total")

    ranking_array = np.asarray(ranking_values, dtype=float)
    if len(ranking_array) != len(baseline_data):
        raise ValueError("Ranking values must align with baseline output data")

    finite = np.isfinite(ranking_array)
    groups = pd.Series(
        pd.array([pd.NA] * len(ranking_array), dtype="Int64"),
        index=baseline_data.index,
    )
    if not np.any(finite):
        return groups

    finite_weights = effective_weight[finite]
    finite_values = ranking_array[finite]
    if np.any(finite_weights > 0):
        finite_groups = _weighted_quantile_groups(
            finite_values,
            ranking_weight[finite],
            quantiles,
            household_sizes=household_sizes[finite]
            if household_sizes is not None
            else None,
        )
    else:
        finite_groups = np.ones(len(finite_weights), dtype=int)
    finite_groups[finite_values < 0] = -1
    groups.loc[finite] = finite_groups
    return groups
