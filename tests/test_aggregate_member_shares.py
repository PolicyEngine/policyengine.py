"""SUM of a group variable at another entity adds up members' shares.

``Aggregate`` and ``ChangeAggregate`` divide a group's value equally among its
members when they sum it at another entity. For MEAN, COUNT and every filter,
each unit has the full value of every group it shares members with.

The random populations use UK-shaped tables. People link to a household and to
a benefit unit drawn independently, so the two can nest or cross, and people
who could share a group carry the same weight. An oracle works out each result
from the list of people, without ``map_to_entity``. As in the UK model's
output, the person table has its own ``universal_credit`` column.
"""

import math
from collections import namedtuple

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from microdf import MicroDataFrame
from pydantic import BaseModel, ConfigDict

from policyengine.core import Dataset, Simulation, map_to_entity
from policyengine.outputs.aggregate import Aggregate, AggregateType
from policyengine.outputs.change_aggregate import (
    ChangeAggregate,
    ChangeAggregateType,
)
from policyengine.tax_benefit_models.uk import (
    PolicyEngineUKDataset,
    UKYearData,
    uk_latest,
)

ENTITIES = ("person", "benunit", "household")
VARIABLES = {
    "age": "person",
    "employment_income": "person",
    "universal_credit": "benunit",
    "household_net_income": "household",
}

# ``people`` holds (household, benunit) IDs, ``weights`` and ``units`` map each
# entity to its rows' weights and IDs, and ``values`` maps each variable to one
# value per row of its entity.
Population = namedtuple("Population", "people units weights values")


def _simulation(population: Population) -> Simulation:
    tables = {}
    for entity in ENTITIES:
        table = {
            f"{entity}_id": population.units[entity],
            f"{entity}_weight": population.weights[entity],
        }
        if entity == "person":
            table["household_id"] = [h for h, _ in population.people]
            table["benunit_id"] = [b for _, b in population.people]
            # The person table's own copy, which nothing below should read.
            table["universal_credit"] = -1.0
        for variable, values in population.values.items():
            if uk_latest.get_variable(variable).entity == entity:
                table[variable] = values
        tables[entity] = MicroDataFrame(pd.DataFrame(table), weights=f"{entity}_weight")
    dataset = PolicyEngineUKDataset(
        name="Test",
        description="Test dataset",
        filepath=None,
        year=2024,
        data=UKYearData(**tables),
    )
    return Simulation(
        dataset=dataset,
        tax_benefit_model_version=uk_latest,
        output_dataset=dataset,
    )


def _aggregate(population, variable, aggregate_type, entity=None, **filters):
    aggregate = Aggregate(
        simulation=_simulation(population),
        variable=variable,
        aggregate_type=aggregate_type,
        entity=entity,
        **filters,
    )
    aggregate.run()
    return aggregate.result


def _change(baseline, reform, variable, aggregate_type, entity=None, **filters):
    aggregate = ChangeAggregate(
        baseline_simulation=_simulation(baseline),
        reform_simulation=_simulation(reform),
        variable=variable,
        aggregate_type=aggregate_type,
        entity=entity,
        **filters,
    )
    aggregate.run()
    return aggregate.result


# The oracle


def _members(population, entity) -> list[list[int]]:
    """The positions of the people in each of the entity's units."""
    if entity == "person":
        return [[i] for i in range(len(population.people))]
    link = ("household", "benunit").index(entity)
    return [
        [i for i, person in enumerate(population.people) if person[link] == unit]
        for unit in population.units[entity]
    ]


def _full_values(population, variable, entity) -> list[float]:
    """Each unit's value when a group passes its full value to each unit."""
    owner, values = VARIABLES[variable], population.values[variable]
    if owner == entity:
        return list(values)
    sources = _members(population, owner)
    return [
        sum(value for value, source in zip(values, sources) if set(source) & set(unit))
        for unit in _members(population, entity)
    ]


def _shares(population, variable, entity) -> list[float]:
    """Each unit's value when a group's members each take an equal share."""
    owner, values = VARIABLES[variable], population.values[variable]
    if owner == entity:
        return list(values)
    share = {
        i: value / len(source)
        for value, source in zip(values, _members(population, owner))
        for i in source
    }
    return [sum(share[i] for i in unit) for unit in _members(population, entity)]


def _expected(aggregate_type, weights, full, shares, passes):
    """The weighted statistic over the units that pass."""
    rows = [row for row in zip(weights, full, shares, passes) if row[3]]
    if aggregate_type == "sum":
        return sum(weight * share for weight, _, share, _ in rows)
    count = sum(weight for weight, *_ in rows)
    if aggregate_type == "count":
        return count
    return sum(weight * value for weight, value, *_ in rows) / count if rows else None


def _assert_matches(result, expected):
    if expected is None:
        assert math.isnan(result)
    else:
        # Shares are quotients, so totals of 0 need an absolute tolerance.
        assert result == pytest.approx(expected, rel=1e-9, abs=1e-6)


# Random populations


@st.composite
def populations(draw, reforms: int = 0) -> list[Population]:
    """A baseline population and ``reforms`` copies with other amounts."""
    people, sites = [], []
    for site in range(draw(st.integers(1, 3))):
        weight = draw(st.sampled_from([0.5, 1.0, 2.0, 7.0]))
        for _ in range(draw(st.integers(1, 5))):
            people.append(tuple(10 * site + draw(st.integers(0, 2)) for _ in range(2)))
            sites.append(weight)
    units = {"person": list(range(len(people)))}
    weights = {"person": sites}
    for link, entity in enumerate(("household", "benunit")):
        weight_of = {person[link]: w for person, w in zip(people, sites)}
        if draw(st.booleans()):
            weight_of[99] = 3.0  # a group with no members
        units[entity] = draw(st.permutations(sorted(weight_of)))
        weights[entity] = [weight_of[unit] for unit in units[entity]]
    # Few distinct amounts, so that filters and thresholds often bind.
    amounts = st.sampled_from([-600, -50, 0, 100, 150, 700, 1_400])
    return [
        Population(
            people,
            units,
            weights,
            {
                variable: [draw(amounts) for _ in units[owner]]
                for variable, owner in VARIABLES.items()
            },
        )
        for _ in range(1 + reforms)
    ]


filters = st.one_of(
    st.none(),
    st.tuples(
        st.sampled_from(sorted(VARIABLES)),
        st.sampled_from(["eq", "leq", "geq"]),
        st.sampled_from([0, 100, 150, 700]),
    ),
)
COMPARE = {
    "eq": lambda value, limit: value == limit,
    "leq": lambda value, limit: value <= limit,
    "geq": lambda value, limit: value >= limit,
}


def _passes(population, entity, chosen) -> list[bool]:
    if chosen is None:
        return [True] * len(population.units[entity])
    variable, comparison, limit = chosen
    return [
        COMPARE[comparison](value, limit)
        for value in _full_values(population, variable, entity)
    ]


def _filter_arguments(chosen) -> dict:
    if chosen is None:
        return {}
    variable, comparison, limit = chosen
    return {"filter_variable": variable, f"filter_variable_{comparison}": limit}


@settings(max_examples=100, deadline=None)
@given(populations())
def test_sum_is_the_same_at_every_entity(drawn):
    """Every value counts once, except that a memberless group's goes nowhere."""
    (population,) = drawn
    for variable, owner in VARIABLES.items():
        rows = list(
            zip(
                population.weights[owner],
                population.values[variable],
                _members(population, owner),
            )
        )
        own = _aggregate(population, variable, "sum")
        _assert_matches(own, sum(weight * value for weight, value, _ in rows))
        lost = sum(weight * value for weight, value, members in rows if not members)
        for entity in ENTITIES:
            if entity != owner:
                total = _aggregate(population, variable, "sum", entity)
                _assert_matches(total, own - lost)


@settings(max_examples=200, deadline=None)
@given(
    drawn=populations(),
    variable=st.sampled_from(sorted(VARIABLES)),
    entity=st.sampled_from(ENTITIES),
    aggregate_type=st.sampled_from(["sum", "mean", "count"]),
    chosen=filters,
)
def test_aggregate_matches_the_oracle(drawn, variable, entity, aggregate_type, chosen):
    """SUM adds shares; MEAN, COUNT and the filters read full values."""
    (population,) = drawn
    result = _aggregate(
        population, variable, aggregate_type, entity, **_filter_arguments(chosen)
    )
    expected = _expected(
        aggregate_type,
        population.weights[entity],
        _full_values(population, variable, entity),
        _shares(population, variable, entity),
        _passes(population, entity, chosen),
    )
    _assert_matches(result, expected)


@settings(max_examples=200, deadline=None)
@given(
    drawn=populations(reforms=1),
    variable=st.sampled_from(sorted(VARIABLES)),
    entity=st.sampled_from(ENTITIES),
    aggregate_type=st.sampled_from(["sum", "mean", "count"]),
    chosen=filters,
    threshold=st.one_of(
        st.none(),
        st.tuples(
            st.sampled_from(["change_geq", "change_leq", "change_eq"]),
            st.sampled_from([-150, 0, 100, 600]),
        ),
        st.tuples(
            st.sampled_from(["relative_change_geq", "relative_change_leq"]),
            st.sampled_from([-0.5, 0, 0.5]),
        ),
    ),
)
def test_change_aggregate_matches_the_oracle(
    drawn, variable, entity, aggregate_type, chosen, threshold
):
    """Thresholds test full changes and filters test the baseline's values."""
    baseline, reform = drawn
    before = _full_values(baseline, variable, entity)
    changes = [b - a for a, b in zip(before, _full_values(reform, variable, entity))]
    passes = _passes(baseline, entity, chosen)
    limits = {}
    if threshold is not None:
        name, limit = threshold
        limits[name] = limit
        relative = name.startswith("relative")
        tested = [
            (change / value if value else math.nan) if relative else change
            for change, value in zip(changes, before)
        ]
        compare = COMPARE[name.rsplit("_", 1)[1]]
        passes = [ok and compare(value, limit) for ok, value in zip(passes, tested)]
    result = _change(
        baseline,
        reform,
        variable,
        aggregate_type,
        entity,
        **limits,
        **_filter_arguments(chosen),
    )
    share_changes = [
        b - a
        for a, b in zip(
            _shares(baseline, variable, entity), _shares(reform, variable, entity)
        )
    ]
    expected = _expected(
        aggregate_type, baseline.weights[entity], changes, share_changes, passes
    )
    _assert_matches(result, expected)


# A worked example. Household 1 (weight 2) holds benefit unit 1 (two adults
# and a child) and benefit unit 2 (a pensioner); household 2 (weight 5) holds
# one adult in benefit unit 3.
BASELINE = Population(
    people=[(1, 1), (1, 1), (1, 1), (1, 2), (2, 3)],
    units={"person": [1, 2, 3, 4, 5], "benunit": [1, 2, 3], "household": [1, 2]},
    weights={"person": [2, 2, 2, 2, 5], "benunit": [2, 2, 5], "household": [2, 5]},
    values={
        "age": [40, 38, 10, 70, 30],
        "employment_income": [30_000, 20_000, 0, 0, 25_000],
        "universal_credit": [300, 0, 90],
        "household_net_income": [800, 100],
    },
)
REFORM = BASELINE._replace(
    values={
        **BASELINE.values,
        "universal_credit": [600, 0, 90],
        "household_net_income": [1_400, 150],
    }
)


@pytest.mark.parametrize("entity", [None, *ENTITIES])
def test_household_sum_counts_each_household_once(entity):
    """800 x 2 + 100 x 5; copying gave 6,900 at person and 3,700 at benunit."""
    result = _aggregate(BASELINE, "household_net_income", AggregateType.SUM, entity)
    assert result == pytest.approx(2_100)


@pytest.mark.parametrize("entity", [None, *ENTITIES])
def test_benefit_unit_sum_ignores_the_person_column_of_the_same_name(entity):
    """300 x 2 + 90 x 5. At person, the two columns used to raise a KeyError."""
    result = _aggregate(BASELINE, "universal_credit", AggregateType.SUM, entity)
    assert result == pytest.approx(1_050)
    change = _change(
        BASELINE, REFORM, "universal_credit", ChangeAggregateType.SUM, entity
    )
    assert change == pytest.approx(300 * 2)


def test_filter_ignores_the_person_column_of_the_same_name():
    """Three people in household 1 and one in household 2 have the credit."""
    credit = dict(filter_variable="universal_credit", filter_variable_geq=50)
    arguments = ("household_net_income", "sum", "person")
    assert _aggregate(BASELINE, *arguments, **credit) == pytest.approx(
        3 * 200 * 2 + 100 * 5
    )
    assert _change(BASELINE, REFORM, *arguments, **credit) == pytest.approx(
        3 * 150 * 2 + 50 * 5
    )


def test_filtered_sum_adds_the_shares_that_pass():
    """The child's quarter of household 1's 800, at its weight of 2."""
    result = _aggregate(
        BASELINE,
        "household_net_income",
        AggregateType.SUM,
        "person",
        filter_variable="age",
        filter_variable_leq=17,
    )
    assert result == pytest.approx(200 * 2)


def test_mean_and_count_keep_full_values():
    """Each person counts with the full income of their household."""
    arguments = (BASELINE, "household_net_income")
    mean = _aggregate(*arguments, AggregateType.MEAN, "person")
    count = _aggregate(*arguments, AggregateType.COUNT, "person")
    total = _aggregate(*arguments, AggregateType.SUM, "person")
    assert mean == pytest.approx((8 * 800 + 5 * 100) / 13)
    assert count == pytest.approx(13)
    assert total / count != pytest.approx(mean)


def test_change_threshold_tests_the_full_household_change():
    """Household 1 gains 600, so its four people pass change_geq=500.

    Their shares of 150 each would fail it, and adding the full change of
    each would give 4,800.
    """
    arguments = (BASELINE, REFORM, "household_net_income")
    count = _change(*arguments, ChangeAggregateType.COUNT, "person", change_geq=500)
    total = _change(*arguments, ChangeAggregateType.SUM, "person", change_geq=500)
    assert count == pytest.approx(4 * 2)
    assert total == pytest.approx(600 * 2)
    exact = _change(*arguments, ChangeAggregateType.SUM, "person", change_eq=600)
    assert exact == pytest.approx(600 * 2)


def test_filters_test_full_values():
    """Household 1 has 800 in all, but each member's share of it is 200."""
    arguments = ("household_net_income", "sum", "person")
    rich = dict(filter_variable="household_net_income", filter_variable_geq=500)
    assert _aggregate(BASELINE, *arguments, **rich) == pytest.approx(800 * 2)
    assert _change(BASELINE, REFORM, *arguments, **rich) == pytest.approx(600 * 2)


def test_quantile_filters_rank_full_values():
    """All five people are in the bottom half by household income.

    Household 1 has 800 and household 2 has 300, so the four people in
    household 1 hold the median and nobody is above it. Their shares of 200
    would rank them below household 2's one person, and leave that person out.
    """
    incomes = {"household_net_income": [800, 300]}
    baseline = BASELINE._replace(values={**BASELINE.values, **incomes})
    incomes = {"household_net_income": [1_400, 350]}
    reform = BASELINE._replace(values={**BASELINE.values, **incomes})
    half = dict(filter_variable="household_net_income", quantile=2, quantile_leq=1)
    earnings = _aggregate(baseline, "employment_income", "sum", "person", **half)
    assert earnings == pytest.approx((30_000 + 20_000) * 2 + 25_000 * 5)
    change = _change(baseline, reform, "household_net_income", "sum", "person", **half)
    assert change == pytest.approx(600 * 2 + 50 * 5)


def test_relative_threshold_tests_the_full_change_of_a_crossing_unit():
    """Benefit unit 2 holds one of household 1's three members and all of 2.

    Household 1 goes from 120 to 180 and household 2 stays at 80. In full
    values, unit 2 goes from 200 to 260, up 30%. In shares, it would go from
    120 to 140, up 17%, and miss the 25% threshold.
    """
    baseline = Population(
        people=[(1, 1), (1, 1), (1, 2), (2, 2), (2, 2)],
        units={"person": [1, 2, 3, 4, 5], "benunit": [1, 2], "household": [1, 2]},
        weights={"person": [2] * 5, "benunit": [2, 2], "household": [2, 2]},
        values={"household_net_income": [120, 80]},
    )
    reform = baseline._replace(values={"household_net_income": [180, 80]})
    arguments = (baseline, reform, "household_net_income", "sum", "benunit")
    # Both units pass, so household 1's whole gain counts.
    assert _change(*arguments, relative_change_geq=0.25) == pytest.approx(60 * 2)
    # Unit 1 alone gains 50%, and has two of household 1's three members.
    assert _change(*arguments, relative_change_eq=0.5) == pytest.approx(40 * 2)


def test_sum_uses_the_target_entity_weights():
    """People keep their own weights when their household's differ."""
    population = BASELINE._replace(weights={**BASELINE.weights, "household": [8, 11]})
    arguments = (population, "household_net_income", "sum")
    assert _aggregate(*arguments, "person") == pytest.approx(800 * 2 + 100 * 5)
    assert _aggregate(*arguments, "household") == pytest.approx(800 * 8 + 100 * 11)
    reform = population._replace(values=REFORM.values)
    change = _change(population, reform, *arguments[1:], "person")
    assert change == pytest.approx(600 * 2 + 50 * 5)
    # A group's weight divides like any other amount.
    weight = _aggregate(population, "household_weight", "sum", "person")
    assert weight == pytest.approx(8 * 2 + 11 * 5)


def test_count_does_not_divide():
    """A variable of categories has no shares, but people can be counted."""
    values = {**BASELINE.values, "tenure_type": ["RENT_PRIVATELY", "OWNED_OUTRIGHT"]}
    population = BASELINE._replace(values=values)
    count = _aggregate(population, "tenure_type", "count", "person")
    assert count == pytest.approx(4 * 2 + 5)


def test_id_filter_reads_each_persons_own_link():
    """Person 2 links to household 99, which the household table lacks."""
    baseline = Population(
        people=[(1, 1), (99, 1)],
        units={"person": [1, 2], "benunit": [1], "household": [1]},
        weights={"person": [2, 3], "benunit": [2], "household": [2]},
        values={"employment_income": [10, 20]},
    )
    reform = baseline._replace(values={"employment_income": [11, 24]})
    arguments = ("employment_income", "sum", "person")
    for household, level, change in [(1, 10 * 2, 1 * 2), (99, 20 * 3, 4 * 3)]:
        chosen = dict(filter_variable="household_id", filter_variable_eq=household)
        assert _aggregate(baseline, *arguments, **chosen) == pytest.approx(level)
        assert _change(baseline, reform, *arguments, **chosen) == pytest.approx(change)


class _Tables(BaseModel):
    """Output data that defines only its tables and ``map_to_entity``."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    person: MicroDataFrame
    benunit: MicroDataFrame
    household: MicroDataFrame

    def map_to_entity(self, *args, **kwargs):
        return map_to_entity(dict(self), *args, **kwargs)


def _with_plain_tables(population):
    """The population's simulation, with its tables in a ``_Tables``."""
    simulation = _simulation(population)
    data = simulation.output_dataset.data
    tables = _Tables(**{entity: getattr(data, entity) for entity in ENTITIES})
    simulation.output_dataset = Dataset(
        name="Test", description="Test dataset", filepath=None, year=2024, data=tables
    )
    return simulation


def test_data_needs_only_tables_and_a_mapper():
    """``Dataset.data`` can be any object, so it may not name its person entity."""
    baseline, reform = _with_plain_tables(BASELINE), _with_plain_tables(REFORM)
    arguments = dict(variable="household_net_income", entity="person")
    total = Aggregate(simulation=baseline, aggregate_type="sum", **arguments)
    mean = Aggregate(simulation=baseline, aggregate_type="mean", **arguments)
    change = ChangeAggregate(
        baseline_simulation=baseline,
        reform_simulation=reform,
        aggregate_type="sum",
        **arguments,
    )
    for output in (total, mean, change):
        output.run()
    assert total.result == pytest.approx(800 * 2 + 100 * 5)
    assert mean.result == pytest.approx((8 * 800 + 5 * 100) / 13)
    assert change.result == pytest.approx(600 * 2 + 50 * 5)


def test_change_filter_reads_the_baseline():
    """Only household 1 has 125 or more before the reform; both do after it."""
    total = _change(
        BASELINE,
        REFORM,
        "household_net_income",
        ChangeAggregateType.SUM,
        "person",
        filter_variable="household_net_income",
        filter_variable_geq=125,
    )
    assert total == pytest.approx(600 * 2)
