"""Single-household calculation for the UK model.

.. code-block:: python

    import policyengine as pe

    # Lone parent + one child, £30k wages.
    result = pe.uk.calculate_household(
        people=[
            {"age": 32, "employment_income": 30000},
            {"age": 6},
        ],
        benunit={"would_claim_child_benefit": True},
        year=2026,
    )
    print(result.person[0].income_tax)
    print(result.benunit.child_benefit)
    print(result.household.hbai_household_net_income)

With a policyengine-uk that has firms (a root ``firm`` entity), ``firms``
adds firms to the calculation, one dict of firm variables per firm, and
``result.firm`` lists their results in the same order.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from policyengine.tax_benefit_models.common import (
    EntityResult,
    HouseholdResult,
    dispatch_extra_variables,
    normalize_axes,
    validate_annual_household_inputs,
    values_for_entity,
)
from policyengine.tax_benefit_models.common.reform import (
    _reform_dict_to_parameter_values,
)
from policyengine.utils.household_validation import validate_household_input
from policyengine.utils.parametric_reforms import reform_dict_from_parameter_values

from .model import UK_FIRM_ENTITY, uk_latest


def _default_output_columns(
    extra_by_entity: Mapping[str, list[str]],
) -> dict[str, list[str]]:
    merged: dict[str, list[str]] = {}
    for entity, defaults in uk_latest.entity_variables.items():
        columns = list(defaults)
        for extra in extra_by_entity.get(entity, []):
            if extra not in columns:
                columns.append(extra)
        merged[entity] = columns
    for entity, extras in extra_by_entity.items():
        merged.setdefault(entity, list(extras))
    return merged


def _without_firm_columns(
    columns: Mapping[str, list[str]],
    extra_by_entity: Mapping[str, list[str]],
) -> dict[str, list[str]]:
    """The output columns of a calculation without firms: no firm results.

    Raises if ``extra_variables`` names firm variables.
    """
    if extra_by_entity.get(UK_FIRM_ENTITY):
        raise ValueError(
            "extra_variables names firm variables "
            f"({', '.join(extra_by_entity[UK_FIRM_ENTITY])}), but no firms "
            "were passed. Pass firms=[{...}] to calculate them."
        )
    return {
        entity: list(names)
        for entity, names in columns.items()
        if entity != UK_FIRM_ENTITY
    }


def _safe_convert(value: Any) -> Any:
    try:
        return float(value)
    except (ValueError, TypeError):
        return str(value) if value is not None else None


def _build_situation(
    *,
    people: list[Mapping[str, Any]],
    benunit: Mapping[str, Any],
    household: Mapping[str, Any],
    year: int,
    axes: Optional[list[Any]] = None,
    firms: Optional[list[Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    year_str = str(year)

    def _periodise(spec: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        return {key: {year_str: value} for key, value in spec.items() if key != "id"}

    person_ids = [f"person_{i}" for i in range(len(people))]
    persons = {pid: _periodise(person) for pid, person in zip(person_ids, people)}

    def _group(spec: Mapping[str, Any]) -> dict[str, Any]:
        return {"members": list(person_ids), **_periodise(spec)}

    situation = {
        "people": persons,
        "benunits": {"benunit_0": _group(benunit)},
        "households": {"household_0": _group(household)},
    }
    if firms:
        # policyengine-uk's firms entry: each firm's inputs, by name.
        situation["firms"] = {
            f"firm_{i}": _periodise(firm) for i, firm in enumerate(firms)
        }
    if axes is not None:
        situation["axes"] = axes
    return situation


_ALLOWED_KWARGS = frozenset(
    {
        "people",
        "benunit",
        "household",
        "firms",
        "year",
        "reform",
        "extra_variables",
        "axes",
    }
)


def _raise_unexpected_kwargs(unexpected: Mapping[str, Any]) -> None:
    from difflib import get_close_matches

    lines = ["calculate_household received unsupported keyword arguments:"]
    for name in unexpected:
        suggestions = get_close_matches(name, _ALLOWED_KWARGS, n=1, cutoff=0.5)
        hint = f" (did you mean '{suggestions[0]}'?)" if suggestions else ""
        if name in {"tax_unit", "marital_unit", "family", "spm_unit"}:
            hint = (
                f" — `{name}` is US-only; the UK groups persons into a single `benunit`"
            )
        lines.append(f"  - '{name}'{hint}")
    lines.append(
        "Valid kwargs: people, benunit, household, firms, year, reform, "
        "extra_variables, axes."
    )
    raise TypeError("\n".join(lines))


def calculate_household(
    *,
    people: list[Mapping[str, Any]],
    benunit: Optional[Mapping[str, Any]] = None,
    household: Optional[Mapping[str, Any]] = None,
    firms: Optional[list[Mapping[str, Any]]] = None,
    year: int = 2026,
    reform: Optional[Mapping[str, Any]] = None,
    extra_variables: Optional[list[str]] = None,
    axes: Optional[list[Any]] = None,
    **unexpected: Any,
) -> HouseholdResult:
    """Compute tax and benefit variables for a single UK household.

    Args:
        people: One dict per person (keys are UK variable names).
            Must be non-empty.
        benunit, household: Optional per-entity overrides.
        firms: Optional firms, one dict of firm variables per firm. Needs a
            policyengine-uk whose ``firm`` is a root entity. Firms are not
            members of the household. Their results are under
            ``result.firm``, a list in the same order, and are not expanded
            along ``axes``.
        year: Calendar year. Defaults to 2026.
        reform: Optional reform dict. Scalars start at ``{year}-01-01``.
            ``YYYY-MM-DD`` keys are effective dates; a value lasts until
            the next effective date or the end of the model horizon.
            ``YYYY-MM-DD.YYYY-MM-DD`` keys specify inclusive intervals.
            Invalid parameter paths raise with a close-match suggestion.
        extra_variables: Flat list of extra UK variables to compute;
            the library dispatches each to its entity.
        axes: Optional household-calculator axes. Pass either the lower-level
            ``[[{"name": ..., "min": ..., "max": ..., "count": ...}]]``
            shape or a flat list of axis dictionaries. Missing ``period``
            values default to ``year``. When axes are present, result values
            are lists ordered by the axis grid instead of scalars.

    Returns:
        :class:`HouseholdResult` with dot-accessible entity results.

    Raises:
        ValueError: on unknown or mis-placed variable names,
            unknown reform parameter paths, non-annual ``year`` values,
            or periodized household input values.
        TypeError: on US-only kwargs (``tax_unit``, etc.) or other
            unsupported keyword arguments.
    """
    if unexpected:
        _raise_unexpected_kwargs(unexpected)

    people = list(people)
    benunit_dict = dict(benunit or {})
    household_dict = dict(household or {})
    with_firms = firms is not None
    firm_dicts = [dict(firm) for firm in firms or []]
    if with_firms and not uk_latest.has_firms:
        raise ValueError(
            "firms needs a policyengine-uk whose firm entity is a root entity; "
            "the installed policyengine-uk has no firms."
        )
    year = validate_annual_household_inputs(
        year=year,
        entities={
            "people": people,
            "benunit": [benunit_dict],
            "household": [household_dict],
            **({"firms": firm_dicts} if with_firms else {}),
        },
        listed_entities=("firms",),
    )

    from policyengine_uk import Simulation

    validate_household_input(
        model_version=uk_latest,
        entities={
            "person": people,
            "benunit": [benunit_dict],
            "household": [household_dict],
            **({UK_FIRM_ENTITY: firm_dicts} if with_firms else {}),
        },
        listed_entities=(UK_FIRM_ENTITY,),
    )

    extra_by_entity = dispatch_extra_variables(
        model_version=uk_latest,
        names=extra_variables or [],
    )
    output_columns = _default_output_columns(extra_by_entity)
    if not with_firms:
        output_columns = _without_firm_columns(output_columns, extra_by_entity)
    reform_values = _reform_dict_to_parameter_values(
        reform or {}, year=year, model_version=uk_latest
    )
    reform_dict = reform_dict_from_parameter_values(reform_values)
    normalized_axes = normalize_axes(axes=axes, year=year, model_version=uk_latest)
    axes_active = normalized_axes is not None

    simulation = Simulation(
        situation=_build_situation(
            people=people,
            benunit=benunit_dict,
            household=household_dict,
            year=year,
            axes=normalized_axes,
            firms=firm_dicts,
        ),
        reform=reform_dict,
    )

    from policyengine.tax_benefit_models.uk import capital_gains_responses

    # The capital gains realisation response the calculation applies.
    response_record = capital_gains_responses.build_record(
        simulation,
        year,
        capital_gains_responses.request((("reform", reform_values),)),
    )

    result = HouseholdResult()
    for entity, columns in output_columns.items():
        raw = {
            variable: list(simulation.calculate(variable, period=year, map_to=entity))
            for variable in columns
        }
        if entity == "person":
            result["person"] = [
                EntityResult(
                    {
                        variable: values_for_entity(
                            [_safe_convert(value) for value in raw[variable]],
                            entity_index=i,
                            entity_count=len(people),
                            axes_active=axes_active,
                        )
                        for variable in columns
                    }
                )
                for i in range(len(people))
            ]
        elif entity == UK_FIRM_ENTITY:
            # Firms are not expanded along axes: one value per firm.
            result[entity] = [
                EntityResult(
                    {variable: _safe_convert(raw[variable][i]) for variable in columns}
                )
                for i in range(len(firm_dicts))
            ]
        else:
            result[entity] = EntityResult(
                {
                    variable: (
                        [_safe_convert(value) for value in raw[variable]]
                        if axes_active
                        else _safe_convert(raw[variable][0])
                    )
                    for variable in columns
                }
            )
    result["provenance"] = {capital_gains_responses.RECORD_KEY: response_record}
    return result
