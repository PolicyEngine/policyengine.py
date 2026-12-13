"""Inequality analysis output types."""

from enum import Enum
from itertools import pairwise
from typing import Any, Optional, Union

import numpy as np
import pandas as pd
from pydantic import ConfigDict

from policyengine.core import Output, Simulation


class USInequalityPreset(str, Enum):
    """Preset configurations for US inequality analysis."""

    STANDARD = "standard"
    CBO_COMPARABLE = "cbo_comparable"


_FLOAT64 = np.finfo(np.float64)


def _dyadic_integers(values: np.ndarray) -> tuple[list[int], int]:
    """Express integers and finite binary floats as integers over a common denominator."""
    ratios = [value.as_integer_ratio() for value in values.tolist()]
    denominator = max((divisor for _, divisor in ratios), default=1)
    integers = [numerator * (denominator // divisor) for numerator, divisor in ratios]
    return integers, denominator


def _ratio_as_float(numerator: int, denominator: int) -> float:
    try:
        return numerator / denominator
    except OverflowError:
        return float("-inf") if (numerator < 0) != (denominator < 0) else float("inf")


def _weighted_income_total(
    values: np.ndarray, weights: np.ndarray
) -> float | np.floating:
    total: np.floating
    if np.result_type(values, weights) != np.float64:
        total = (values * weights).sum()
        return total

    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        products = values * weights
        total = products.sum()
        if products.size == 0:
            return total
        absolute_total = float(np.abs(products).sum())

    # Allow for product and addition rounding, including subnormal products.
    error_bound = products.size * (
        float(_FLOAT64.eps) * absolute_total + float(_FLOAT64.smallest_subnormal)
    )
    if abs(total) > error_bound or (
        absolute_total == 0 and not np.any((values != 0) & (weights != 0))
    ):
        return total
    if not (np.isfinite(values).all() and np.isfinite(weights).all()):
        return total

    # Keep the exact exponents through multiplication and summation.
    incomes, income_denominator = _dyadic_integers(values)
    row_weights, weight_denominator = _dyadic_integers(weights)
    numerator = sum(income * weight for income, weight in zip(incomes, row_weights))
    return _ratio_as_float(numerator, income_denominator * weight_denominator)


def _outside_fast_gini_range(values: np.ndarray) -> bool:
    # Values in this range are multiples of 2**-152. This leaves room in
    # binary64 for gaps, weight fractions and products over up to 2**63 rows.
    magnitudes = np.abs(values)
    outside = (magnitudes > 2.0**100) | ((magnitudes < 2.0**-100) & (magnitudes != 0))
    return bool(outside.any())


def _exact_gini(sorted_values: np.ndarray, sorted_weights: np.ndarray) -> float:
    # The common scales cancel from the Gini ratio. Integer gaps and weight
    # sums let us defer rounding until the final division.
    values, _ = _dyadic_integers(sorted_values)
    weights, _ = _dyadic_integers(sorted_weights)
    total_weight = sum(weights)
    total_income = sum(value * weight for value, weight in zip(values, weights))
    if total_weight == 0 or total_income == 0:
        return 0.0

    lower_weight = 0
    weighted_gaps = 0
    for weight, (lower, upper) in zip(weights, pairwise(values)):
        lower_weight += weight
        weighted_gaps += (upper - lower) * lower_weight * (total_weight - lower_weight)
    return _ratio_as_float(weighted_gaps, total_weight * total_income)


def _large_integers(array: np.ndarray, limit: int) -> bool:
    # Compare as Python ints so neither uint64 promotion nor abs(int64.min)
    # can obscure a value outside the range.
    return array.dtype.kind in "iu" and (
        int(array.min()) < -limit or int(array.max()) > limit
    )


def _gini(values: np.ndarray, weights: np.ndarray) -> float:
    """Calculate weighted Gini coefficient.

    Args:
        values: Array of income values
        weights: Array of weights

    Returns:
        The weighted Gini coefficient. For nonnegative incomes and survey
        weights with positive totals, the mathematical coefficient lies in
        [0, 1]. Signed incomes can give a value outside that interval. Empty
        inputs, zero total weight, and zero weighted income return 0.0.
    """
    # Handle edge cases
    if len(values) == 0:
        return 0.0

    # Sort by values. A stable sort keeps equal values in the order they were
    # passed in; numpy's default sort orders them differently on different
    # CPUs, which changes the floating-point sums below.
    sorted_indices = np.argsort(values, kind="stable")
    sorted_values = values[sorted_indices]
    # Float64 represents consecutive integers through 2**53. Check before
    # converting, and bound integer weight sums without summing in a fixed
    # width dtype. The exact path uses Python ints for gaps and products.
    if (
        (
            _large_integers(values, 2**53)
            or _large_integers(weights, 2**53 // len(values))
        )
        and np.isfinite(values).all()
        and np.isfinite(weights).all()
    ):
        return _exact_gini(sorted_values, weights[sorted_indices])

    # Promote before differences, cumulative sums and weight fractions.
    weights = weights.astype(np.result_type(weights.dtype, np.float64), copy=False)
    sorted_weights = weights[sorted_indices]
    sorted_values = sorted_values.astype(
        np.result_type(values.dtype, np.float64), copy=False
    )
    if (
        sorted_values.dtype == sorted_weights.dtype == np.float64
        and (
            _outside_fast_gini_range(sorted_values)
            or _outside_fast_gini_range(sorted_weights)
        )
        and np.isfinite(sorted_values).all()
        and np.isfinite(sorted_weights).all()
    ):
        return _exact_gini(sorted_values, sorted_weights)

    if weights.sum() == 0:
        return 0.0

    cumulative_weights = np.cumsum(sorted_weights)
    total_weight = cumulative_weights[-1]
    total_weighted_value = _weighted_income_total(sorted_values, sorted_weights)

    if total_weighted_value == 0:
        return 0.0

    # Each income gap contributes to pairs with one row on either side.
    lower_weight_fractions = cumulative_weights[:-1] / total_weight
    upper_weights = np.cumsum(sorted_weights[:0:-1])[::-1]
    weighted_gaps = np.diff(sorted_values) * lower_weight_fractions * upper_weights
    return float(np.sum(weighted_gaps) / total_weighted_value)


def _numeric_input(series: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Preserve integer columns and mark missing rows separately."""
    numeric = pd.to_numeric(series, errors="coerce")
    if pd.api.types.is_integer_dtype(numeric.dtype):
        dtype = (
            np.uint64
            if pd.api.types.is_unsigned_integer_dtype(numeric.dtype)
            else np.int64
        )
        return numeric.to_numpy(dtype=dtype, na_value=0), numeric.notna().to_numpy()

    values = numeric.to_numpy(dtype=float)
    return values, ~np.isnan(values)


def _series_for_entity(
    simulation: Simulation, variable_name: str, target_entity: str, data: pd.DataFrame
) -> pd.Series:
    """Return a variable series aligned to the requested entity."""
    variable = simulation.tax_benefit_model_version.get_variable(variable_name)

    if variable.entity != target_entity:
        mapped = simulation.output_dataset.data.map_to_entity(
            variable.entity,
            target_entity,
            columns=[variable_name],
        )
        return mapped[variable_name]

    return data[variable_name]


class Inequality(Output):
    """Single inequality measure result - represents one database row.

    This is a single-simulation output type that calculates inequality
    metrics for a given income variable, optionally filtered by
    demographic variables.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    simulation: Simulation
    income_variable: str
    entity: str = "household"
    weight_multiplier_variable: Optional[str] = None
    equivalization_variable: Optional[str] = None
    equivalization_power: float = 0.0

    # Optional demographic filters
    filter_variable: Optional[str] = None
    filter_variable_eq: Optional[Any] = None
    filter_variable_leq: Optional[Any] = None
    filter_variable_geq: Optional[Any] = None

    # Results populated by run()
    gini: Optional[float] = None
    top_10_share: Optional[float] = None
    top_1_share: Optional[float] = None
    bottom_50_share: Optional[float] = None

    def run(self):
        """Calculate inequality metrics."""
        # Get target entity data
        target_entity = self.entity
        data = getattr(self.simulation.output_dataset.data, target_entity)

        income_series = _series_for_entity(
            self.simulation, self.income_variable, target_entity, data
        )

        # Get weights
        weight_col = f"{target_entity}_weight"
        if weight_col in data.columns:
            weights = data[weight_col]
        else:
            weights = pd.Series(np.ones(len(income_series)), index=income_series.index)

        if self.weight_multiplier_variable is not None:
            weight_multiplier = _series_for_entity(
                self.simulation,
                self.weight_multiplier_variable,
                target_entity,
                data,
            )
            weights = weights * weight_multiplier

        # Apply demographic filter if specified
        if self.filter_variable is not None:
            filter_series = _series_for_entity(
                self.simulation, self.filter_variable, target_entity, data
            )

            # Build filter mask
            mask = filter_series.notna()
            if self.filter_variable_eq is not None:
                mask &= filter_series == self.filter_variable_eq
            if self.filter_variable_leq is not None:
                mask &= filter_series <= self.filter_variable_leq
            if self.filter_variable_geq is not None:
                mask &= filter_series >= self.filter_variable_geq

            # Apply mask
            income_series = income_series[mask]
            weights = weights[mask]

        equivalization_arr = None
        if self.equivalization_variable is not None and self.equivalization_power != 0:
            equivalization_series = _series_for_entity(
                self.simulation,
                self.equivalization_variable,
                target_entity,
                data,
            )
            if self.filter_variable is not None:
                equivalization_series = equivalization_series[mask]
            equivalization_arr = pd.to_numeric(
                equivalization_series, errors="coerce"
            ).to_numpy(dtype=float)

        values, valid_income = _numeric_input(income_series)
        weights_arr, valid_weight = _numeric_input(weights)
        valid_mask = valid_income & valid_weight
        if equivalization_arr is not None:
            valid_mask &= ~np.isnan(equivalization_arr) & (equivalization_arr > 0)

        values = values[valid_mask]
        weights_arr = weights_arr[valid_mask]
        if equivalization_arr is not None:
            values = values / np.power(
                equivalization_arr[valid_mask], self.equivalization_power
            )

        # Calculate Gini coefficient
        self.gini = _gini(values, weights_arr)

        # Keep the original float64 products and tie ordering for shares.
        values = values.astype(float, copy=False)
        weights_arr = weights_arr.astype(float, copy=False)
        if len(values) > 0 and weights_arr.sum() > 0:
            total_income = np.sum(values * weights_arr)

            if total_income > 0:
                # Sort by income. A stable sort ranks households with equal
                # incomes in row order, so the same rows count the same
                # households towards each share on every CPU.
                sorted_indices = np.argsort(values, kind="stable")
                sorted_values = values[sorted_indices]
                sorted_weights = weights_arr[sorted_indices]

                # Cumulative weight fractions
                cumulative_weights = np.cumsum(sorted_weights)
                total_weight = cumulative_weights[-1]
                weight_fractions = cumulative_weights / total_weight

                # Top 10% share
                top_10_mask = weight_fractions > 0.9
                self.top_10_share = float(
                    np.sum(sorted_values[top_10_mask] * sorted_weights[top_10_mask])
                    / total_income
                )

                # Top 1% share
                top_1_mask = weight_fractions > 0.99
                self.top_1_share = float(
                    np.sum(sorted_values[top_1_mask] * sorted_weights[top_1_mask])
                    / total_income
                )

                # Bottom 50% share
                bottom_50_mask = weight_fractions <= 0.5
                self.bottom_50_share = float(
                    np.sum(
                        sorted_values[bottom_50_mask] * sorted_weights[bottom_50_mask]
                    )
                    / total_income
                )
            else:
                self.top_10_share = 0.0
                self.top_1_share = 0.0
                self.bottom_50_share = 0.0
        else:
            self.top_10_share = 0.0
            self.top_1_share = 0.0
            self.bottom_50_share = 0.0


# Default income variables for each country
UK_INEQUALITY_INCOME_VARIABLE = "equiv_hbai_household_net_income"
US_INEQUALITY_INCOME_VARIABLE = "household_net_income"


def calculate_uk_inequality(
    simulation: Simulation,
    income_variable: str = UK_INEQUALITY_INCOME_VARIABLE,
    filter_variable: Optional[str] = None,
    filter_variable_eq: Optional[Any] = None,
    filter_variable_leq: Optional[Any] = None,
    filter_variable_geq: Optional[Any] = None,
) -> Inequality:
    """Calculate inequality metrics for a UK simulation.

    Args:
        simulation: The simulation to analyse
        income_variable: Income variable to use (default: equiv_hbai_household_net_income)
        filter_variable: Optional variable to filter by
        filter_variable_eq: Filter for exact match
        filter_variable_leq: Filter for less than or equal
        filter_variable_geq: Filter for greater than or equal

    Returns:
        Inequality object with Gini and income share metrics
    """
    inequality = Inequality(
        simulation=simulation,
        income_variable=income_variable,
        entity="household",
        filter_variable=filter_variable,
        filter_variable_eq=filter_variable_eq,
        filter_variable_leq=filter_variable_leq,
        filter_variable_geq=filter_variable_geq,
    )
    inequality.run()
    return inequality


def calculate_us_inequality(
    simulation: Simulation,
    income_variable: str = US_INEQUALITY_INCOME_VARIABLE,
    preset: Union[USInequalityPreset, str] = USInequalityPreset.STANDARD,
    filter_variable: Optional[str] = None,
    filter_variable_eq: Optional[Any] = None,
    filter_variable_leq: Optional[Any] = None,
    filter_variable_geq: Optional[Any] = None,
) -> Inequality:
    """Calculate inequality metrics for a US simulation.

    Args:
        simulation: The simulation to analyse
        income_variable: Income variable to use (default: household_net_income)
        preset: Optional preset for weighting/equivalization
        filter_variable: Optional variable to filter by
        filter_variable_eq: Filter for exact match
        filter_variable_leq: Filter for less than or equal
        filter_variable_geq: Filter for greater than or equal

    Returns:
        Inequality object with Gini and income share metrics
    """
    preset = USInequalityPreset(preset)
    inequality_kwargs = {}

    if preset == USInequalityPreset.CBO_COMPARABLE:
        inequality_kwargs = {
            "weight_multiplier_variable": "household_count_people",
            "equivalization_variable": "household_count_people",
            "equivalization_power": 0.5,
        }

    inequality = Inequality(
        simulation=simulation,
        income_variable=income_variable,
        entity="household",
        **inequality_kwargs,
        filter_variable=filter_variable,
        filter_variable_eq=filter_variable_eq,
        filter_variable_leq=filter_variable_leq,
        filter_variable_geq=filter_variable_geq,
    )
    inequality.run()
    return inequality
