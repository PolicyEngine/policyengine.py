"""Inequality analysis output types."""

from enum import Enum
from itertools import chain
from math import fsum
from typing import Any, Optional, Union

import numpy as np
import pandas as pd
from pydantic import ConfigDict

from policyengine.core import Output, Simulation


class USInequalityPreset(str, Enum):
    """Preset configurations for US inequality analysis."""

    STANDARD = "standard"
    CBO_COMPARABLE = "cbo_comparable"


def _weighted_income_total(
    values: np.ndarray, weights: np.ndarray
) -> float | np.floating:
    products = values * weights
    total = products.sum()
    if products.dtype != np.float64 or not np.isfinite(total):
        return total

    # Allow for one product rounding and up to one addition per row.
    error_bound = np.finfo(np.float64).eps * products.size * np.abs(products).sum()
    if not 0 < error_bound < np.inf or abs(total) > error_bound:
        return total

    # Split each mantissa into two parts of at most 26 significant bits.
    # Sum the exact partial products to recover the total after cancellation.
    mantissas, exponents = np.frexp(np.stack((values, weights)))
    high = np.ldexp(np.rint(np.ldexp(mantissas, 26)), -26)
    income_high, weight_high = high
    income_low, weight_low = mantissas - high
    product_exponents = exponents[0] + exponents[1]
    return fsum(
        chain.from_iterable(
            np.ldexp(income_part * weight_part, product_exponents).tolist()
            for income_part in (income_high, income_low)
            for weight_part in (weight_high, weight_low)
        )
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
    if len(values) == 0 or weights.sum() == 0:
        return 0.0

    # Sort by values
    sorted_indices = np.argsort(values)
    sorted_values = values[sorted_indices]
    sorted_weights = weights[sorted_indices]

    # Promote incomes before computing products and differences.
    sorted_values = sorted_values.astype(
        np.result_type(values.dtype, np.float64), copy=False
    )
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

        # Convert to numpy arrays
        values = pd.to_numeric(income_series, errors="coerce").to_numpy(dtype=float)
        weights_arr = pd.to_numeric(weights, errors="coerce").to_numpy(dtype=float)

        # Remove invalid values
        valid_mask = ~np.isnan(values) & ~np.isnan(weights_arr)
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

        # Calculate income shares
        if len(values) > 0 and weights_arr.sum() > 0:
            total_income = np.sum(values * weights_arr)

            if total_income > 0:
                # Sort by income
                sorted_indices = np.argsort(values)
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
