"""Shared weighted grouping for decile-based outputs."""

from collections.abc import Iterator
from itertools import accumulate
from operator import index, mul
from typing import Any, Optional

import numpy as np
import pandas as pd

_LIMB_BITS = 32
_LIMB_MASK = (1 << _LIMB_BITS) - 1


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


def _get_household_sizes(baseline_data: Any) -> np.ndarray:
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
    return people_count


def _household_effective_weights(
    household_weight: np.ndarray, household_sizes: np.ndarray
) -> np.ndarray:
    """Return the rounded household products used for reporting and validation."""
    with np.errstate(over="ignore", under="ignore"):
        return household_weight * household_sizes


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

    people_count = _get_household_sizes(baseline_data)
    return analysis_weight, _household_effective_weights(analysis_weight, people_count)


def _integer_weight_units(weights: np.ndarray) -> Iterator[int]:
    # Every float is an exact fraction with a power-of-two denominator.
    # Express all weights in common units without rounding.
    float_weights: list[float] = weights.tolist()
    denominator = max(weight.as_integer_ratio()[1] for weight in float_weights)
    for weight in float_weights:
        numerator, divisor = weight.as_integer_ratio()
        yield numerator * (denominator // divisor)


def _binary64_weight_parts(weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    bits = weights.view(np.uint64)
    exponents = ((bits >> np.uint64(52)) & np.uint64(0x7FF)).astype(np.int16)
    mantissas = bits & np.uint64((1 << 52) - 1)
    np.bitwise_or(mantissas, np.uint64(1 << 52), out=mantissas, where=exponents != 0)
    # Subnormal numbers use the same scale as the lowest normal exponent.
    # Leave the common bias in place since only differences in scale matter.
    np.maximum(exponents, 1, out=exponents)
    return mantissas, exponents


def _exact_prefix_limbs(
    mantissas: np.ndarray, shifts: np.ndarray, total_bits: int
) -> list[np.ndarray]:
    prefixes: list[np.ndarray] = []
    carry = None
    for offset in range(0, total_bits, _LIMB_BITS):
        relative_shift = shifts - offset
        digits = np.left_shift(
            mantissas, np.maximum(relative_shift, 0).astype(np.uint64)
        )
        right_shift = np.maximum(-relative_shift, 0)
        if offset >= 64:
            # A mantissa cannot contribute a digit that lies beyond its width.
            digits[right_shift >= 64] = 0
            np.minimum(right_shift, 63, out=right_shift)
        np.right_shift(digits, right_shift.astype(np.uint64), out=digits)
        digits &= np.uint64(_LIMB_MASK)
        np.cumsum(digits, out=digits)
        if carry is not None:
            digits += carry
        prefixes.append(digits.astype(np.uint32))
        np.right_shift(digits, np.uint64(_LIMB_BITS), out=digits)
        carry = digits
    return prefixes


def _first_prefix_above(prefixes: list[np.ndarray], cutoff: int) -> int:
    low, high = 0, prefixes[0].size
    for offset, prefix in reversed(list(enumerate(prefixes))):
        digit = np.uint32((cutoff >> (_LIMB_BITS * offset)) & _LIMB_MASK)
        # All remaining prefixes share their higher digits, so this slice
        # is sorted by the current digit.
        candidates = prefix[low:high]
        first_equal = int(np.searchsorted(candidates, digit, side="left"))
        high = low + int(np.searchsorted(candidates, digit, side="right"))
        low += first_equal
        if low == high:
            break
    return high


def _aligned_weight_parts(
    weights: np.ndarray,
    household_sizes: Optional[np.ndarray],
) -> Optional[tuple[np.ndarray, np.ndarray, int]]:
    mantissas, exponents = _binary64_weight_parts(weights)
    if household_sizes is not None:
        size_mantissas, size_exponents = _binary64_weight_parts(household_sizes)
        # Move factors of two from the household size mantissa into its scale.
        # The isolated lowest set bit converts exactly to a float for frexp.
        _, size_shifts = np.frexp(size_mantissas & -size_mantissas)
        np.maximum(size_shifts - 1, 0, out=size_shifts)
        np.right_shift(
            size_mantissas, size_shifts.astype(np.uint64), out=size_mantissas
        )
        product_bits = (
            int(mantissas.max()).bit_length() + int(size_mantissas.max()).bit_length()
        )
        if product_bits > 64:
            return None
        mantissas *= size_mantissas
        exponents += size_exponents
        exponents += size_shifts.astype(np.int16)

    positive = mantissas != 0
    minimum = int(exponents.min(where=positive, initial=np.iinfo(np.int16).max))
    maximum = int(exponents.max(where=positive, initial=0))
    span = maximum - minimum
    if span > _LIMB_BITS:
        return None
    # Zero weights do not constrain the common scale.
    exponents -= minimum
    np.clip(exponents, 0, span, out=exponents)
    return mantissas, exponents, int(mantissas.max()).bit_length() + span


def _vectorized_weighted_quantile_groups(
    values: np.ndarray,
    weights: np.ndarray,
    quantiles: int,
    *,
    household_sizes: Optional[np.ndarray],
) -> Optional[np.ndarray]:
    rows = values.size
    # Each prefix digit plus incoming carry is at most rows * 2**32 - 1.
    # Also bound the number of cutoff searches for large or sparse group counts.
    if rows > 1 << _LIMB_BITS or quantiles > min(rows, 256):
        return None
    parts = _aligned_weight_parts(weights, household_sizes)
    if parts is None:
        return None

    mantissas, shifts, weight_bits = parts
    order = np.argsort(values)
    sorted_values = values[order]
    total_bits = weight_bits + (rows - 1).bit_length()
    prefixes = _exact_prefix_limbs(mantissas[order], shifts[order], total_bits)
    total = sum(
        int(prefix[-1]) << (_LIMB_BITS * i) for i, prefix in enumerate(prefixes)
    )

    groups = np.empty(rows, dtype=np.int64)
    start = 0
    for group in range(1, quantiles):
        stop = _first_prefix_above(prefixes, total * group // quantiles)
        # If a cutoff bisects a tie, the whole tie belongs above the cutoff.
        if 0 < stop < rows and sorted_values[stop - 1] == sorted_values[stop]:
            stop = int(np.searchsorted(sorted_values, sorted_values[stop], side="left"))
        groups[order[start:stop]] = group
        start = stop
    groups[order[start:]] = quantiles
    return groups


def _weighted_quantile_groups(
    values: np.ndarray,
    weights: np.ndarray,
    quantiles: int,
    *,
    household_sizes: Optional[np.ndarray],
) -> np.ndarray:
    quantiles = index(quantiles)
    if quantiles == 1:
        return np.ones(values.size, dtype=np.int64)

    groups = _vectorized_weighted_quantile_groups(
        values, weights, quantiles, household_sizes=household_sizes
    )
    if groups is not None:
        return groups

    unique_values, tie_blocks = np.unique(values, return_inverse=True)
    block_weights = [0] * unique_values.size

    weight_units = _integer_weight_units(weights)
    if household_sizes is not None:
        # The common unit for the products is the product of the two units.
        weight_units = map(mul, weight_units, _integer_weight_units(household_sizes))
    for block, weight in zip(tie_blocks, weight_units):
        block_weights[block] += weight

    total = sum(block_weights)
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
    use their entity survey weights without an additional multiplier. Computed
    groups assign finite negative rankings ``-1``, consistent with the US
    income-decile convention. The UK HBAI series resets negative income to
    zero before ranking.

    Precomputed groups are returned unchanged. Callers that use values outside
    ``1..quantiles`` (including the conventional ``-1`` sentinel) can therefore
    intentionally exclude rows from reported groups. Shared analysis code can
    pass ``validated_effective_weight`` to supply the effective weights directly.
    When computed from household columns, grouping uses exact products of
    survey weights and household sizes. Computed grouping requires a positive
    total effective weight across all rows. When finite rankings exist, their
    total effective weight must be positive. For households, both checks use
    the floating-point products used by intra-decile aggregation.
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
        ranking_weight = _get_analysis_weight(baseline_data, entity=entity)
        if entity == "household":
            household_sizes = _get_household_sizes(baseline_data)
    else:
        ranking_weight = np.asarray(validated_effective_weight, dtype=float)
        if len(ranking_weight) != len(baseline_data):
            raise ValueError(
                "Effective grouping weights must align with baseline output data"
            )
        _validate_nonnegative_finite(ranking_weight, name="Effective grouping weights")

    if household_sizes is None:
        positive_weight = ranking_weight > 0
    else:
        positive_weight = (
            _household_effective_weights(ranking_weight, household_sizes) > 0
        )
    if not np.any(positive_weight):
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

    finite_values = ranking_array[finite]
    if not np.any(positive_weight[finite]):
        raise ValueError(
            "Finite ranking values must have a positive effective weight total"
        )
    finite_groups = _weighted_quantile_groups(
        finite_values,
        ranking_weight[finite],
        quantiles,
        household_sizes=household_sizes[finite]
        if household_sizes is not None
        else None,
    )
    finite_groups[finite_values < 0] = -1
    groups.loc[finite] = finite_groups
    return groups
