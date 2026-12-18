from difflib import get_close_matches
from enum import Enum
from typing import Any, Optional

import numpy as np
import pandas as pd
from microdf import MicroDataFrame, MicroSeries

from policyengine.core import Output, Simulation, Variable, map_to_entity


class AggregateType(str, Enum):
    SUM = "sum"
    MEAN = "mean"
    COUNT = "count"


def get_aggregate_variable(
    simulation: Simulation,
    variable: str,
    context: str,
) -> Variable:
    """Return a model variable with an aggregation-specific error message."""
    model_version = simulation.tax_benefit_model_version
    try:
        return model_version.get_variable(variable)
    except ValueError as exc:
        candidates = sorted(model_version.variables_by_name)
        suggestions = get_close_matches(variable, candidates, n=3, cutoff=0.65)
        suggestion_text = (
            f" Did you mean: {', '.join(repr(name) for name in suggestions)}?"
            if suggestions
            else ""
        )
        raise ValueError(
            f"{context} references missing variable '{variable}' in "
            f"{model_version.model.id} version {model_version.version}."
            f"{suggestion_text}"
        ) from exc


def number_rows(table: Any) -> Any:
    """Return the table with its rows labelled 0 to n - 1.

    ``map_to_entity`` labels the rows it returns 0 to n - 1, in the target
    table's index order. Once every table is numbered, that is each table's
    row order, so a column of the target table lines up by label with
    values mapped to it. A named index level, which may hold IDs, becomes a
    column.
    """
    if table.index.equals(pd.RangeIndex(len(table))):
        return table
    frame = pd.DataFrame(table)
    named = [
        name
        for name in frame.index.names
        if name is not None and name not in frame.columns
    ]
    if named:
        frame = frame.reset_index(level=named)
    frame = frame.reset_index(drop=True)
    if not isinstance(table, MicroDataFrame):
        return frame
    weights = getattr(table, "weights_col", None)
    if weights not in frame.columns:
        weights = None if table.weights is None else np.asarray(table.weights)
    return MicroDataFrame(frame, weights=weights)


def numbered_entity_data(entity_data: dict[str, Any]) -> dict[str, Any]:
    """Return each entity's table with its rows numbered by ``number_rows``."""
    return {name: number_rows(table) for name, table in entity_data.items()}


def _as_floats(values: Any) -> np.ndarray:
    """Return the values as floats, with pandas' missing values as NaN."""
    array = np.asarray(values)
    floats: np.ndarray = (
        pd.Series(array, dtype=object)
        .astype("Float64")
        .to_numpy(dtype=float, na_value=np.nan)
        if array.dtype == object
        else array.astype(float)
    )
    return floats


def split_to_entity(
    entity_data: dict[str, MicroDataFrame],
    source_entity: str,
    target_entity: str,
    values: Any,
    person_entity: str = "person",
) -> MicroSeries:
    """Map source values to an entity so that a weighted sum counts each once.

    Each value of a group entity splits equally among the people linked to
    the group, and each target unit receives the shares of its own members;
    this is ``map_to_entity``'s ``divide`` mapping. A person target receives
    its own share. People with no target link count in their group's split
    but pass their share to no target, and a group with no members or no ID
    passes its value to no one. Source rows that share an ID act as one
    group: at a group target their shares add up, and at a person target
    each gives its members another row, as ``map_to_entity`` does.

    A person source has one member per value, and a same-entity target needs
    no mapping, so both use ``map_to_entity``'s default mapping.

    Args:
        entity_data: Entity names mapped to their tables.
        source_entity: The entity the values belong to.
        target_entity: The entity to map the values to.
        values: One number per source row, in the source table's row order.
            Missing values become NaN.
        person_entity: The name of the person entity.

    Returns:
        A MicroSeries of floats with target weights, in the row order that
        ``map_to_entity`` gives the same mapping.
    """
    values = _as_floats(values)
    if source_entity in (person_entity, target_entity):
        return map_to_entity(
            entity_data,
            source_entity,
            target_entity,
            person_entity=person_entity,
            values=values,
        )
    # Divide splits every value column of the tables it joins, so give it
    # only the people's IDs and weights and the source's own ID.
    person = pd.DataFrame(entity_data[person_entity])
    source = pd.DataFrame(entity_data[source_entity])
    own_ids = [
        key
        for key in (f"{source_entity}_id", f"{person_entity}_{source_entity}_id")
        if key in source.columns
    ]
    tables = {
        **entity_data,
        person_entity: person[
            [col for col in person.columns if str(col).endswith(("_id", "_weight"))]
        ],
        source_entity: source[own_ids[:1]],
    }
    return map_to_entity(
        tables,
        source_entity,
        target_entity,
        person_entity=person_entity,
        values=values,
        how="divide",
    )


def get_output_entity_data(
    simulation: Simulation,
    entity: str,
    context: str,
) -> Any:
    """Return output data for an entity with a clear error if it is unavailable."""
    if simulation.output_dataset is None or simulation.output_dataset.data is None:
        raise ValueError(
            f"{context} requires simulation '{simulation.id}' to have an "
            "output dataset before aggregation."
        )

    try:
        return getattr(simulation.output_dataset.data, entity)
    except AttributeError as exc:
        raise ValueError(
            f"{context} references entity '{entity}', but simulation "
            f"'{simulation.id}' has no output data for that entity."
        ) from exc


def require_output_column(
    data: Any,
    variable: str,
    entity: str,
    simulation: Simulation,
    context: str,
) -> None:
    """Raise a descriptive error when a known variable was not materialized."""
    if variable in data.columns:
        return

    model_version = simulation.tax_benefit_model_version
    raise ValueError(
        f"{context} variable '{variable}' exists in {model_version.model.id} "
        f"version {model_version.version}, but is not present in simulation "
        f"'{simulation.id}' output data for entity '{entity}'. Add '{variable}' "
        f"to {model_version.__class__.__name__}.entity_variables or pass it via "
        "Simulation.extra_variables before running the simulation."
    )


class Aggregate(Output):
    """A weighted sum, mean or count of one variable in one simulation.

    ``entity`` picks the units to aggregate over; it defaults to the
    variable's own entity. A person variable aggregated at a group entity
    adds up each group's members.

    For a group variable at any other entity, SUM gives each unit its
    members' equal shares of the group's value (see ``split_to_entity``), so
    a household's value counts once however many people or smaller groups it
    holds. MEAN, COUNT and the filters give each unit the full value of its
    group instead. At a person entity, for example, MEAN of
    ``household_net_income`` is the mean income of each person's household,
    so SUM divided by COUNT no longer equals MEAN. A filtered SUM adds the
    shares of the units that pass: summing ``household_net_income`` over
    people under 18 returns children's equal shares of their households'
    income.

    An unfiltered SUM at another entity equals the SUM at the variable's own
    entity when every group has members, every member links to a unit of
    the target entity, and every person carries the weight of each unit
    they belong to, as in the US and UK datasets, where every entity takes
    its household's weight.

    ``run`` numbers each table's rows from 0 before it maps values between
    entities (see ``number_rows``), so index labels don't change results.
    """

    simulation: Simulation
    variable: str
    aggregate_type: AggregateType
    entity: Optional[str] = None

    filter_variable: Optional[str] = None
    filter_variable_eq: Optional[Any] = None
    filter_variable_leq: Optional[Any] = None
    filter_variable_geq: Optional[Any] = None
    filter_variable_describes_quantiles: bool = False

    # Convenient quantile specification (alternative to describes_quantiles)
    quantile: Optional[int] = (
        None  # Number of quantiles (e.g., 10 for deciles, 5 for quintiles)
    )
    quantile_eq: Optional[int] = None  # Exact quantile (e.g., 3 for 3rd decile)
    quantile_leq: Optional[int] = (
        None  # Maximum quantile (e.g., 5 for bottom 5 deciles)
    )
    quantile_geq: Optional[int] = None  # Minimum quantile (e.g., 9 for top 2 deciles)

    result: Optional[Any] = None

    def run(self):
        # Convert quantile specification to describes_quantiles format
        if self.quantile is not None:
            self.filter_variable_describes_quantiles = True
            if self.quantile_eq is not None:
                # For a specific quantile, filter between (quantile-1)/n and quantile/n
                self.filter_variable_geq = (self.quantile_eq - 1) / self.quantile
                self.filter_variable_leq = self.quantile_eq / self.quantile
            elif self.quantile_leq is not None:
                self.filter_variable_leq = self.quantile_leq / self.quantile
            elif self.quantile_geq is not None:
                self.filter_variable_geq = (self.quantile_geq - 1) / self.quantile

        var_obj = get_aggregate_variable(
            self.simulation, self.variable, "Aggregate.variable"
        )

        # Get the target entity data
        target_entity = self.entity or var_obj.entity
        data = number_rows(
            get_output_entity_data(self.simulation, target_entity, "Aggregate.entity")
        )
        output_data = self.simulation.output_dataset.data
        entity_data = numbered_entity_data(output_data.entity_data)
        person_entity = output_data.person_entity

        # Map variable to target entity if needed
        if var_obj.entity != target_entity:
            source_data = get_output_entity_data(
                self.simulation, var_obj.entity, "Aggregate.variable"
            )
            require_output_column(
                source_data,
                self.variable,
                var_obj.entity,
                self.simulation,
                "Aggregate.variable",
            )
            if self.aggregate_type == AggregateType.SUM:
                series = split_to_entity(
                    entity_data,
                    var_obj.entity,
                    target_entity,
                    source_data[self.variable],
                    person_entity=person_entity,
                )
            else:
                mapped = map_to_entity(
                    entity_data,
                    var_obj.entity,
                    target_entity,
                    person_entity=person_entity,
                    columns=[self.variable],
                )
                series = mapped[self.variable]
        else:
            require_output_column(
                data,
                self.variable,
                target_entity,
                self.simulation,
                "Aggregate.variable",
            )
            series = data[self.variable]

        # Apply filters
        if self.filter_variable is not None:
            filter_var_obj = get_aggregate_variable(
                self.simulation, self.filter_variable, "Aggregate.filter_variable"
            )

            if filter_var_obj.entity != target_entity:
                filter_source_data = get_output_entity_data(
                    self.simulation,
                    filter_var_obj.entity,
                    "Aggregate.filter_variable",
                )
                require_output_column(
                    filter_source_data,
                    self.filter_variable,
                    filter_var_obj.entity,
                    self.simulation,
                    "Aggregate.filter_variable",
                )
                filter_mapped = map_to_entity(
                    entity_data,
                    filter_var_obj.entity,
                    target_entity,
                    person_entity=person_entity,
                    columns=[self.filter_variable],
                )
                filter_series = filter_mapped[self.filter_variable]
            else:
                require_output_column(
                    data,
                    self.filter_variable,
                    target_entity,
                    self.simulation,
                    "Aggregate.filter_variable",
                )
                filter_series = data[self.filter_variable]

            if self.filter_variable_describes_quantiles:
                if self.filter_variable_eq is not None:
                    threshold = filter_series.quantile(self.filter_variable_eq)
                    series = series[filter_series <= threshold]
                if self.filter_variable_leq is not None:
                    threshold = filter_series.quantile(self.filter_variable_leq)
                    series = series[filter_series <= threshold]
                if self.filter_variable_geq is not None:
                    threshold = filter_series.quantile(self.filter_variable_geq)
                    series = series[filter_series >= threshold]
            else:
                if self.filter_variable_eq is not None:
                    series = series[filter_series == self.filter_variable_eq]
                if self.filter_variable_leq is not None:
                    series = series[filter_series <= self.filter_variable_leq]
                if self.filter_variable_geq is not None:
                    series = series[filter_series >= self.filter_variable_geq]

        # Aggregate - MicroSeries will automatically apply weights
        if self.aggregate_type == AggregateType.SUM:
            self.result = series.sum()
        elif self.aggregate_type == AggregateType.MEAN:
            self.result = series.mean()
        elif self.aggregate_type == AggregateType.COUNT:
            self.result = series.count()
