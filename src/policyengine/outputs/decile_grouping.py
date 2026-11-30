"""Shared weighted grouping for decile-based outputs."""

from fractions import Fraction
from math import nextafter
from typing import Any, Optional

import numpy as np
import pandas as pd
from microdf import MicroSeries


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
    return analysis_weight, analysis_weight * people_count


def _groups_from_ranks(
    ranks: np.ndarray, total_weight: float, quantiles: int
) -> np.ndarray:
    scaled = (ranks / total_weight) * quantiles
    groups = np.ceil(scaled)
    nearest = np.rint(scaled)
    near_boundary = (
        (nearest > 0)
        & (nearest < quantiles)
        & (np.abs(scaled - nearest) <= 2 * np.spacing(nearest))
    )
    if near_boundary.any():
        # Division and multiplication can round across an integer boundary.
        # Compare the original ranks against cutoffs rounded down to a float.
        boundaries, inverse = np.unique(nearest[near_boundary], return_inverse=True)
        total = Fraction(float(total_weight))
        cutoffs = []
        for group in boundaries:
            exact = total * int(group) / quantiles
            cutoff = float(exact)
            cutoffs.append(nextafter(cutoff, -np.inf) if cutoff > exact else cutoff)
        groups[near_boundary] = boundaries[inverse] + (
            ranks[near_boundary] > np.asarray(cutoffs)[inverse]
        )
    return np.asarray(np.clip(groups, 1, quantiles), dtype=int)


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
    pass ``validated_effective_weight`` to reuse weights already prepared by
    ``_get_decile_weights``. If all finite rankings carry zero weight,
    the nonnegative ones are assigned group 1.
    """

    if quantiles < 1:
        raise ValueError("quantiles must be at least 1")
    if decile_variable:
        return pd.Series(
            np.asarray(baseline_data[decile_variable]),
            index=baseline_data.index,
        )

    if validated_effective_weight is None:
        _, effective_weight = _get_decile_weights(
            baseline_data,
            entity=entity,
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
    max_weight = finite_weights.max()
    if max_weight == 0:
        finite_groups = np.ones(len(finite_weights), dtype=int)
    else:
        if max_weight >= np.finfo(float).max / len(finite_weights):
            # Rescale by a power of two so the rank and total sums stay finite.
            _, exponent = np.frexp(max_weight)
            finite_weights = np.ldexp(finite_weights, -exponent)
        weighted_values = MicroSeries(
            ranking_array[finite],
            index=baseline_data.index[finite],
            weights=finite_weights,
        )
        ranks = np.asarray(weighted_values.rank(pct=False))
        finite_groups = _groups_from_ranks(ranks, finite_weights.sum(), quantiles)
    finite_groups[ranking_array[finite] < 0] = -1
    groups.loc[finite] = finite_groups
    return groups
