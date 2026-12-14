"""Intra-decile impact output.

Computes the distribution of income change categories within each decile.
Each row represents one decile (1-10) or the overall result (decile=0),
with five proportion columns summing to ~1.0.

Percentage income changes determine the category.

  - lose_more_than_5pct:  change <= -5%
  - lose_less_than_5pct:  -5% < change <= -0.1%
  - no_change:            -0.1% < change <= 0.1%
  - gain_less_than_5pct:  0.1% < change <= 5%
  - gain_more_than_5pct:  change > 5%

Proportions use effective weights. For households, multiply the survey weight
by the number of people in the household. Other entities use their survey weight.
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from pydantic import ConfigDict

from policyengine.core import Output, OutputCollection, Simulation
from policyengine.outputs.decile_analysis import (
    _prepare_decile_analysis,
    _PreparedDecileAnalysis,
)
from policyengine.outputs.decile_grouping import _integer_weight_units

# The 5-category thresholds
BOUNDS = [-np.inf, -0.05, -1e-3, 1e-3, 0.05, np.inf]
CATEGORY_NAMES = [
    "lose_more_than_5pct",
    "lose_less_than_5pct",
    "no_change",
    "gain_less_than_5pct",
    "gain_more_than_5pct",
]

_INTRA_DECILE_RESULT_COLUMNS = [
    "lose_more_than_5pct",
    "lose_less_than_5pct",
    "no_change",
    "gain_less_than_5pct",
    "gain_more_than_5pct",
]


@dataclass(frozen=True)
class _IntraDecileImpactValues:
    """Category proportions based on effective weights for one population."""

    lose_more_than_5pct: Optional[float]
    lose_less_than_5pct: Optional[float]
    no_change: Optional[float]
    gain_less_than_5pct: Optional[float]
    gain_more_than_5pct: Optional[float]


def _exact_category_proportions(
    weights: np.ndarray, income_change: np.ndarray
) -> list[float]:
    categories = np.searchsorted(BOUNDS[1:-1], income_change, side="left")
    category_units = [0] * len(CATEGORY_NAMES)
    for category, units in zip(categories, _integer_weight_units(weights)):
        category_units[category] += units
    total_units = sum(category_units)
    return [units / total_units for units in category_units]


def _category_proportions(
    weights: np.ndarray, income_change: np.ndarray, max_weight: float
) -> list[float]:
    float_info = np.finfo(float)
    if max_weight > float_info.max / (2 * weights.size):
        # Integer sums preserve small weights when finite sums may overflow.
        return _exact_category_proportions(weights, income_change)

    total_weight = float(np.sum(weights))
    proportions = []
    for lower, upper in zip(BOUNDS[:-1], BOUNDS[1:]):
        in_category = income_change <= upper
        if lower != -np.inf:
            in_category &= income_change > lower
        category_weight = float(np.sum(weights[in_category]))
        proportion = category_weight / total_weight
        if category_weight > 0 and proportion < float_info.tiny:
            # A rounded intermediate sum can move a subnormal share across
            # the rounding midpoint, including the midpoint next to zero.
            return _exact_category_proportions(weights, income_change)
        proportions.append(proportion)
    return proportions


def _calculate_intra_decile_values(
    analysis: _PreparedDecileAnalysis,
    *,
    decile: Optional[int],
) -> _IntraDecileImpactValues:
    """Calculate category proportions for a decile or the full population."""
    selected = analysis.included.copy()
    if decile is not None:
        selected &= analysis.groups.eq(decile).fillna(False).to_numpy(dtype=bool)

    selected_weights = analysis.effective_weight[selected]
    if not np.all(np.isfinite(selected_weights)):
        raise ValueError("Included effective weights must contain only finite values")

    max_weight = selected_weights.max(initial=0.0)
    if max_weight == 0:
        return _IntraDecileImpactValues(
            lose_more_than_5pct=None,
            lose_less_than_5pct=None,
            no_change=None,
            gain_less_than_5pct=None,
            gain_more_than_5pct=None,
        )

    baseline_income = analysis.baseline_income[selected]
    reform_income = analysis.reform_income[selected]
    # With finite incomes, an overflowing difference has a relative magnitude
    # above every cutoff. Its signed infinity belongs in the outer category.
    with np.errstate(over="ignore"):
        income_change = (reform_income - baseline_income) / np.maximum(
            baseline_income,
            1.0,
        )
    proportions = _category_proportions(selected_weights, income_change, max_weight)

    return _IntraDecileImpactValues(
        lose_more_than_5pct=proportions[0],
        lose_less_than_5pct=proportions[1],
        no_change=proportions[2],
        gain_less_than_5pct=proportions[3],
        gain_more_than_5pct=proportions[4],
    )


class IntraDecileImpact(Output):
    """Proportions in each income change category for a decile.

    For households, the effective weight is the survey weight multiplied by the
    number of people in the household. Other entities use their survey weight.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    baseline_simulation: Simulation
    reform_simulation: Simulation
    income_variable: str = "household_net_income"
    decile_variable: Optional[str] = None  # If set, use pre-computed grouping
    entity: str = "household"
    decile: int  # 1-10 for individual deciles
    quantiles: int = 10

    # Results populated by run()
    lose_more_than_5pct: Optional[float] = None
    lose_less_than_5pct: Optional[float] = None
    no_change: Optional[float] = None
    gain_less_than_5pct: Optional[float] = None
    gain_more_than_5pct: Optional[float] = None

    def run(self) -> None:
        """Calculate intra-decile proportions for this specific decile."""
        analysis = _prepare_decile_analysis(
            self.baseline_simulation,
            self.reform_simulation,
            income_variable=self.income_variable,
            decile_variable=self.decile_variable,
            entity=self.entity,
            quantiles=self.quantiles,
            require_effective_weight=True,
        )
        self._run_from_prepared(analysis)

    def _run_from_prepared(
        self,
        analysis: _PreparedDecileAnalysis,
    ) -> None:
        """Populate this output from already validated shared inputs."""
        values = _calculate_intra_decile_values(
            analysis,
            decile=None if self.decile == 0 else self.decile,
        )
        self.lose_more_than_5pct = values.lose_more_than_5pct
        self.lose_less_than_5pct = values.lose_less_than_5pct
        self.no_change = values.no_change
        self.gain_less_than_5pct = values.gain_less_than_5pct
        self.gain_more_than_5pct = values.gain_more_than_5pct


def compute_intra_decile_impacts(
    baseline_simulation: Simulation,
    reform_simulation: Simulation,
    income_variable: str = "household_net_income",
    decile_variable: Optional[str] = None,
    entity: str = "household",
    quantiles: int = 10,
) -> OutputCollection[IntraDecileImpact]:
    """Compute intra-decile proportions for all deciles and the population.

    Returns:
        OutputCollection containing list of IntraDecileImpact objects
        (deciles 1-N plus the direct overall result at decile=0) and DataFrame.
    """
    analysis = _prepare_decile_analysis(
        baseline_simulation,
        reform_simulation,
        income_variable=income_variable,
        decile_variable=decile_variable,
        entity=entity,
        quantiles=quantiles,
        require_effective_weight=True,
    )
    results = []
    for decile in range(1, quantiles + 1):
        impact = IntraDecileImpact.model_construct(
            baseline_simulation=baseline_simulation,
            reform_simulation=reform_simulation,
            income_variable=income_variable,
            decile_variable=decile_variable,
            entity=entity,
            decile=decile,
            quantiles=quantiles,
        )
        impact._run_from_prepared(analysis)
        results.append(impact)

    overall = IntraDecileImpact.model_construct(
        baseline_simulation=baseline_simulation,
        reform_simulation=reform_simulation,
        income_variable=income_variable,
        decile_variable=decile_variable,
        entity=entity,
        decile=0,
        quantiles=quantiles,
    )
    overall._run_from_prepared(analysis)
    results.append(overall)

    # Create DataFrame
    df = pd.DataFrame(
        [
            {
                "baseline_simulation_id": r.baseline_simulation.id,
                "reform_simulation_id": r.reform_simulation.id,
                "decile": r.decile,
                "lose_more_than_5pct": r.lose_more_than_5pct,
                "lose_less_than_5pct": r.lose_less_than_5pct,
                "no_change": r.no_change,
                "gain_less_than_5pct": r.gain_less_than_5pct,
                "gain_more_than_5pct": r.gain_more_than_5pct,
            }
            for r in results
        ]
    )
    df[_INTRA_DECILE_RESULT_COLUMNS] = df[_INTRA_DECILE_RESULT_COLUMNS].astype(
        "Float64"
    )

    return OutputCollection(outputs=results, dataframe=df)
