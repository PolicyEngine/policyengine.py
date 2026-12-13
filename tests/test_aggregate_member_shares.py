"""SUM of a group variable at another entity counts each value once.

``split_to_entity`` splits each group's value equally among its members and
gives each target unit its members' shares. The random cases link each person
to a household and to a tax unit and an SPM unit inside it, drawn
independently so that the two can cross. Each household draws a weight that
its people and groups share, each group table may hold a group with no
members, and every table's rows are shuffled, sometimes under shuffled index
labels.

The ``Aggregate`` and ``ChangeAggregate`` cases use UK-shaped tables in which
one household holds two benefit units and four people. Their results must not
depend on the tables' index labels. Small fixed tables cover missing, repeated
and string IDs.
"""

from collections import Counter, namedtuple

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from microdf import MicroDataFrame

from policyengine.core import Simulation, map_to_entity
from policyengine.outputs.aggregate import (
    Aggregate,
    AggregateType,
    number_rows,
    split_to_entity,
)
from policyengine.outputs.change_aggregate import (
    ChangeAggregate,
    ChangeAggregateType,
)
from policyengine.tax_benefit_models.uk import (
    PolicyEngineUKDataset,
    UKYearData,
    uk_latest,
)

GROUPS = ("tax_unit", "spm_unit", "household")
# Position of each group's id in a person's (household, spm_unit, tax_unit) triple.
INDEX = {"household": 0, "spm_unit": 1, "tax_unit": 2}
# Ids for groups with no members; person-drawn ids stay below 1,000.
EMPTY_ID = {"household": 9_001, "spm_unit": 9_002, "tax_unit": 9_003}
# Shares are sums of quotients, so exact totals of 0 need an absolute tolerance.
ABS = 1e-6

Case = namedtuple("Case", "data amounts people weights")


def _link(entity: str, prefixed: bool) -> str:
    return f"person_{entity}_id" if prefixed else f"{entity}_id"


def _build(people, amounts, weights, prefixed, relabel, rng):
    """Build entity tables from (household, spm_unit, tax_unit) id triples.

    ``amounts`` maps each entity to {id: amount}; for ``person`` the key is
    the person's position in ``people``. ``relabel`` gives every table
    shuffled, unique index labels.
    """
    order = list(range(len(people)))
    rng.shuffle(order)
    person = pd.DataFrame(
        {
            "person_id": order,
            **{
                _link(e, prefixed): [people[i][INDEX[e]] for i in order] for e in GROUPS
            },
            "person_weight": [weights[people[i][0]] for i in order],
            "value": [float(amounts["person"][i]) for i in order],
        }
    )
    tables = {"person": person}
    for entity in GROUPS:
        household_of = {p[INDEX[entity]]: p[0] for p in people}
        ids = list(amounts[entity])
        rng.shuffle(ids)
        tables[entity] = pd.DataFrame(
            {
                f"{entity}_id": ids,
                f"{entity}_weight": [
                    weights.get(household_of.get(i), 1.0) for i in ids
                ],
                "value": [float(amounts[entity][i]) for i in ids],
            }
        )
    data = {}
    for entity, table in tables.items():
        if relabel:
            table.index = rng.sample(range(10_000), len(table))
        data[entity] = MicroDataFrame(table, weights=f"{entity}_weight")
    return data


@st.composite
def cases(draw) -> Case:
    """Random households of 1-5 people with crossing tax and SPM units."""
    people = []
    weights = {}
    for h in range(draw(st.integers(1, 4))):
        weights[h] = draw(st.sampled_from([0.5, 1.0, 2.0, 7.0]))
        for _ in range(draw(st.integers(1, 5))):
            people.append(
                (
                    h,
                    h * 100 + draw(st.integers(0, 2)),
                    h * 100 + draw(st.integers(0, 2)),
                )
            )
    amounts = {}
    keys = {"person": list(range(len(people)))}
    for entity in GROUPS:
        keys[entity] = sorted({p[INDEX[entity]] for p in people})
        if draw(st.booleans()):
            keys[entity].append(EMPTY_ID[entity])
    for entity, ids in keys.items():
        drawn = draw(
            st.lists(st.integers(-1_000, 100_000), min_size=len(ids), max_size=len(ids))
        )
        amounts[entity] = dict(zip(ids, drawn))
    data = _build(
        people,
        amounts,
        weights,
        prefixed=draw(st.booleans()),
        relabel=draw(st.booleans()),
        rng=draw(st.randoms(use_true_random=False)),
    )
    return Case(data, amounts, people, weights)


def _values(data, entity) -> np.ndarray:
    return pd.DataFrame(data[entity])["value"].to_numpy()


def _split(data, source, target):
    return split_to_entity(data, source, target, _values(data, source))


def _group_order(data, target) -> list:
    """Group targets come back in the order of their index labels."""
    return pd.DataFrame(data[target]).sort_index()[f"{target}_id"].tolist()


def _expected_shares(case: Case, source, target) -> dict:
    """Each target group's members' shares of their source groups' amounts."""
    size = Counter(p[INDEX[source]] for p in case.people)
    expected = {t: 0.0 for t in case.amounts[target]}
    for p in case.people:
        s, t = p[INDEX[source]], p[INDEX[target]]
        expected[t] += case.amounts[source][s] / size[s]
    return expected


def _own_total(case: Case, entity) -> float:
    """Weighted total of the groups that have members."""
    household_of = {p[INDEX[entity]]: p[0] for p in case.people}
    return sum(
        amount * case.weights[household_of[i]]
        for i, amount in case.amounts[entity].items()
        if i in household_of
    )


@settings(max_examples=200, deadline=None)
@given(cases())
def test_split_gives_each_person_its_share(case):
    """A person target gets its group's amount over the group's member count."""
    person = pd.DataFrame(case.data["person"])
    for source in GROUPS:
        size = Counter(p[INDEX[source]] for p in case.people)
        link = next(c for c in person if c.endswith(f"{source}_id"))
        expected = [case.amounts[source][s] / size[s] for s in person[link]]
        shares = _split(case.data, source, "person")
        assert np.asarray(shares) == pytest.approx(expected, abs=ABS), source
        assert np.array_equal(shares.weights, person["person_weight"])


@settings(max_examples=200, deadline=None)
@given(cases())
def test_split_gives_each_group_its_members_shares(case):
    """A group target gets the sum of its members' shares, and agrees with divide."""
    for source in GROUPS:
        for target in GROUPS:
            if source == target:
                continue
            shares = _split(case.data, source, target)
            expected = _expected_shares(case, source, target)
            order = _group_order(case.data, target)
            assert np.asarray(shares) == pytest.approx(
                [expected[t] for t in order], abs=ABS
            ), (source, target)
            divided = map_to_entity(
                case.data, source, target, columns=["value"], how="divide"
            )["value"]
            assert np.asarray(shares) == pytest.approx(np.asarray(divided), abs=ABS), (
                source,
                target,
            )


@settings(max_examples=200, deadline=None)
@given(cases())
def test_split_keeps_each_weighted_total(case):
    """The weighted total at any other entity is the source's own total.

    People and groups share their household's weight, as in the US and UK
    datasets. A group with no members passes its amount to no one.
    """
    for source in GROUPS:
        for target in ("person", *GROUPS):
            if source == target:
                continue
            total = _split(case.data, source, target).sum()
            assert total == pytest.approx(
                _own_total(case, source), rel=1e-9, abs=ABS
            ), (source, target)


@settings(max_examples=100, deadline=None)
@given(cases())
def test_split_keeps_the_default_for_people_and_the_same_entity(case):
    """A person source, or a same-entity target, maps as map_to_entity does."""
    values = _values(case.data, "person")
    for target in GROUPS:
        split = split_to_entity(case.data, "person", target, values)
        summed = map_to_entity(case.data, "person", target, values=values)
        assert np.array_equal(np.asarray(split), np.asarray(summed))
        assert np.array_equal(split.weights, summed.weights)
    for entity in ("person", *GROUPS):
        values = _values(case.data, entity)
        assert np.array_equal(
            np.asarray(split_to_entity(case.data, entity, entity, values)), values
        )


# Aggregate and ChangeAggregate on UK-shaped tables. Household 1 (weight 2)
# holds benefit unit 1 (two adults and a child) and benefit unit 2 (a
# pensioner); household 2 (weight 5) holds one adult in benefit unit 3.
AGES = [40, 38, 10, 70, 30]
WEIGHT = {1: 2.0, 2: 5.0}
PEOPLE_HOUSEHOLD = [1, 1, 1, 1, 2]
PEOPLE_BENUNIT = [1, 1, 1, 2, 3]
BENUNIT_HOUSEHOLD = {1: 1, 2: 1, 3: 2}


def _uk_simulation(household_net_income, universal_credit, labels=None) -> Simulation:
    """UK-shaped tables; ``labels`` gives some of them other index labels."""
    person = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4, 5],
            "benunit_id": PEOPLE_BENUNIT,
            "household_id": PEOPLE_HOUSEHOLD,
            "age": AGES,
            "employment_income": [30_000.0, 20_000.0, 0.0, 0.0, 25_000.0],
            "person_weight": [WEIGHT[h] for h in PEOPLE_HOUSEHOLD],
        }
    )
    benunit = pd.DataFrame(
        {
            "benunit_id": [1, 2, 3],
            "universal_credit": universal_credit,
            "benunit_weight": [WEIGHT[BENUNIT_HOUSEHOLD[b]] for b in (1, 2, 3)],
        }
    )
    household = pd.DataFrame(
        {
            "household_id": [1, 2],
            "household_net_income": household_net_income,
            "household_weight": [WEIGHT[1], WEIGHT[2]],
        }
    )
    tables = {"person": person, "benunit": benunit, "household": household}
    for name, table_labels in (labels or {}).items():
        tables[name] = tables[name].set_axis(table_labels)
    person, benunit, household = tables.values()
    dataset = PolicyEngineUKDataset(
        name="Test",
        description="Test dataset",
        filepath=None,
        year=2024,
        data=UKYearData(
            person=MicroDataFrame(person, weights="person_weight"),
            benunit=MicroDataFrame(benunit, weights="benunit_weight"),
            household=MicroDataFrame(household, weights="household_weight"),
        ),
    )
    return Simulation(
        dataset=dataset,
        tax_benefit_model_version=uk_latest,
        output_dataset=dataset,
    )


BASELINE = dict(
    household_net_income=[800.0, 100.0], universal_credit=[300.0, 0.0, 90.0]
)
REFORM = dict(
    household_net_income=[1_400.0, 150.0], universal_credit=[300.0, 0.0, 90.0]
)


def _aggregate(variable, aggregate_type, entity, labels=None, **filters):
    aggregate = Aggregate(
        simulation=_uk_simulation(**BASELINE, labels=labels),
        variable=variable,
        aggregate_type=aggregate_type,
        entity=entity,
        **filters,
    )
    aggregate.run()
    return aggregate.result


def _change(aggregate_type, entity, labels=None, reform_labels=None, **filters):
    aggregate = ChangeAggregate(
        baseline_simulation=_uk_simulation(**BASELINE, labels=labels),
        reform_simulation=_uk_simulation(**REFORM, labels=reform_labels),
        variable="household_net_income",
        aggregate_type=aggregate_type,
        entity=entity,
        **filters,
    )
    aggregate.run()
    return aggregate.result


@pytest.mark.parametrize("entity", [None, "household", "benunit", "person"])
def test_aggregate_sum_counts_a_household_value_once(entity):
    """800 x 2 + 100 x 5; copying gave 6,900 at person and 3,700 at benunit."""
    result = _aggregate("household_net_income", AggregateType.SUM, entity)
    assert result == pytest.approx(2_100)


@pytest.mark.parametrize("entity", [None, "household", "person"])
def test_aggregate_sum_counts_a_benefit_unit_value_once(entity):
    """300 x 2 + 90 x 5; copying gave 2,250 at person."""
    result = _aggregate("universal_credit", AggregateType.SUM, entity)
    assert result == pytest.approx(1_050)


def test_aggregate_sum_of_a_person_variable_adds_up_members():
    result = _aggregate("employment_income", AggregateType.SUM, "household")
    assert result == pytest.approx(2 * 50_000 + 5 * 25_000)


def test_aggregate_filtered_sum_adds_the_shares_that_pass():
    """The child's quarter of household 1's 800, at its weight of 2."""
    result = _aggregate(
        "household_net_income",
        AggregateType.SUM,
        "person",
        filter_variable="age",
        filter_variable_leq=17,
    )
    assert result == pytest.approx(200 * 2)


def test_aggregate_mean_and_count_keep_full_values():
    """Each person counts with the full income of their household."""
    mean = _aggregate("household_net_income", AggregateType.MEAN, "person")
    count = _aggregate("household_net_income", AggregateType.COUNT, "person")
    assert mean == pytest.approx((8 * 800 + 5 * 100) / 13)
    assert count == pytest.approx(13)
    assert mean != pytest.approx(
        _aggregate("household_net_income", AggregateType.SUM, "person") / count
    )


@pytest.mark.parametrize("entity", [None, "household", "benunit", "person"])
def test_change_sum_counts_a_household_change_once(entity):
    """600 x 2 + 50 x 5."""
    assert _change(ChangeAggregateType.SUM, entity) == pytest.approx(1_450)


def test_change_thresholds_test_the_full_household_change():
    """Household 1 gains 600, so its four people pass change_geq=500.

    Their shares of 150 each would fail the threshold, and copying the full
    change to each of them would sum to 4,800.
    """
    count = _change(ChangeAggregateType.COUNT, "person", change_geq=500)
    total = _change(ChangeAggregateType.SUM, "person", change_geq=500)
    assert count == pytest.approx(4 * 2)
    assert total == pytest.approx(600 * 2)


def test_change_relative_threshold_selects_whole_households():
    """Household 1 gains 75% and household 2 gains 50%."""
    total = _change(ChangeAggregateType.SUM, "person", relative_change_geq=0.6)
    assert total == pytest.approx(600 * 2)


def test_change_filtered_sum_adds_the_shares_that_pass():
    total = _change(
        ChangeAggregateType.SUM,
        "person",
        filter_variable="age",
        filter_variable_geq=65,
    )
    assert total == pytest.approx(150 * 2)


def test_change_mean_keeps_full_changes():
    mean = _change(ChangeAggregateType.MEAN, "person")
    assert mean == pytest.approx((8 * 600 + 5 * 50) / 13)


# Index labels


@pytest.mark.parametrize("people", [[0, 1, 4, 3, 2], [10, 11, 14, 13, 12]])
def test_person_labels_leave_filtered_sums_unchanged(people):
    """The child's share meets the child's own age.

    Lined up by label, the shares met other people's ages: the first labels
    gave 500 and 250, and the second raised an IndexingError and gave 0.
    """
    children = dict(filter_variable="age", filter_variable_leq=17)
    labels = {"person": people}
    total = _aggregate(
        "household_net_income", AggregateType.SUM, "person", labels, **children
    )
    change = _change(ChangeAggregateType.SUM, "person", labels, labels, **children)
    assert total == pytest.approx(200 * 2)
    assert change == pytest.approx(150 * 2)


FILTERS = [
    {},
    dict(filter_variable="age", filter_variable_leq=17),
    dict(filter_variable="age", filter_variable_geq=65),
    dict(filter_variable="household_net_income", filter_variable_geq=500),
    dict(filter_variable="universal_credit", filter_variable_geq=50),
    dict(filter_variable="household_net_income", quantile=4, quantile_leq=2),
]
CHANGE_FILTERS = FILTERS + [
    dict(change_geq=500),
    dict(change_leq=100),
    dict(relative_change_geq=0.6),
]
ENTITIES = st.sampled_from([None, "person", "benunit", "household"])


def _table_labels(size):
    return st.one_of(
        st.none(),
        st.permutations(range(size)),
        st.lists(st.integers(-20, 40), min_size=size, max_size=size, unique=True),
    )


@st.composite
def relabelings(draw) -> dict:
    """Other index labels for some of the tables, as lists."""
    drawn = {
        name: draw(_table_labels(size))
        for name, size in (("person", 5), ("benunit", 3), ("household", 2))
    }
    return {name: list(labels) for name, labels in drawn.items() if labels}


@settings(max_examples=80, deadline=None)
@given(
    labels=relabelings(),
    variable=st.sampled_from(
        ["household_net_income", "universal_credit", "employment_income", "age"]
    ),
    entity=ENTITIES,
    aggregate_type=st.sampled_from(list(AggregateType)),
    filters=st.sampled_from(FILTERS),
)
def test_index_labels_leave_aggregates_unchanged(
    labels, variable, entity, aggregate_type, filters
):
    expected = _aggregate(variable, aggregate_type, entity, **filters)
    result = _aggregate(variable, aggregate_type, entity, labels, **filters)
    assert result == pytest.approx(expected, nan_ok=True)


@settings(max_examples=80, deadline=None)
@given(
    labels=relabelings(),
    reform_labels=relabelings(),
    entity=ENTITIES,
    aggregate_type=st.sampled_from(list(ChangeAggregateType)),
    filters=st.sampled_from(CHANGE_FILTERS),
)
def test_index_labels_leave_change_aggregates_unchanged(
    labels, reform_labels, entity, aggregate_type, filters
):
    """The baseline and reform tables may carry different labels."""
    expected = _change(aggregate_type, entity, **filters)
    result = _change(aggregate_type, entity, labels, reform_labels, **filters)
    assert result == pytest.approx(expected, nan_ok=True)


def test_number_rows_keeps_a_named_index_as_a_column():
    table = MicroDataFrame(
        pd.DataFrame(
            {"household_weight": [1.0, 2.0]},
            index=pd.Index([9, 4], name="household_id"),
        ),
        weights="household_weight",
    )
    numbered = number_rows(table)
    assert list(numbered.index) == [0, 1]
    assert numbered["household_id"].tolist() == [9, 4]
    assert numbered["household_weight"].sum() == pytest.approx(5.0)
    default = MicroDataFrame(
        pd.DataFrame({"household_weight": [1.0]}), weights="household_weight"
    )
    assert number_rows(default) is default


# Missing, repeated and string IDs


def _table(entity, **columns) -> MicroDataFrame:
    table = pd.DataFrame(columns)
    table[f"{entity}_weight"] = 1.0
    return MicroDataFrame(table, weights=f"{entity}_weight")


def _two_tax_units(tax_unit_id, person_tax_unit_id, person_household_id):
    return {
        "person": _table(
            "person",
            person_id=range(1, len(person_tax_unit_id) + 1),
            person_tax_unit_id=person_tax_unit_id,
            person_household_id=person_household_id,
        ),
        "tax_unit": _table("tax_unit", tax_unit_id=tax_unit_id),
        "household": _table(
            "household",
            household_id=sorted({h for h in person_household_id if h is not None}),
        ),
    }


def test_split_passes_nothing_through_a_missing_id():
    """Tax unit 7 splits 100 between persons 1 and 2, and person 2 has no
    household. The tax unit with no ID has no members, and person 3, with no
    tax unit, gets no share; matching their missing IDs gave 130."""
    data = _two_tax_units([7, None], [7, 7, None], [1, None, 1])
    values = [100.0, 80.0]
    households = split_to_entity(data, "tax_unit", "household", values)
    people = np.asarray(split_to_entity(data, "tax_unit", "person", values))
    assert np.asarray(households).tolist() == [50.0]
    assert people[:2].tolist() == [50.0, 50.0]
    assert np.isnan(people[2])


def test_split_reads_missing_numbers_as_nan():
    data = _two_tax_units([7, 8], [7, 7, 8], [1, 2, 2])
    values = pd.Series([100.0, pd.NA], dtype=object)
    households = split_to_entity(data, "tax_unit", "household", values)
    assert households.dtype == np.float64
    assert np.asarray(households).tolist() == [50.0, 50.0]


def test_split_adds_up_rows_that_share_an_id():
    """Both rows with ID 7 split between the tax unit's two people."""
    data = _two_tax_units([7, 7], [7, 7], [1, 2])
    households = split_to_entity(data, "tax_unit", "household", [100.0, 80.0])
    assert np.asarray(households).tolist() == [90.0, 90.0]


def test_split_divides_only_the_mapped_values():
    """String IDs, a text column and a household link held by both people
    and benefit units stay out of the division."""
    data = {
        "person": _table(
            "person",
            person_id=["a", "b", "c"],
            benunit_id=["x", "x", "y"],
            household_id=["h", "h", "h"],
            name=["Ann", "Bo", "Cy"],
        ),
        "benunit": _table("benunit", benunit_id=["x", "y"], household_id=["h", "h"]),
        "household": _table("household", household_id=["h"]),
    }
    people = split_to_entity(data, "benunit", "person", [100.0, 30.0])
    households = split_to_entity(data, "benunit", "household", [100.0, 30.0])
    assert np.asarray(people).tolist() == [50.0, 50.0, 30.0]
    assert np.asarray(households).tolist() == [130.0]
