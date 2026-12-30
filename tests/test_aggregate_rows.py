"""Row labels must not change the units selected by an aggregate."""

import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.outputs.aggregate import Aggregate
from policyengine.outputs.change_aggregate import ChangeAggregate
from tests.test_aggregate_member_shares import Population, _simulation


def _two_people(labels, reform=False, reverse=False):
    simulation = _simulation(
        Population(
            people=[(1, 1), (2, 2)],
            units={name: [1, 2] for name in ("person", "household", "benunit")},
            weights={name: [2.0, 5.0] for name in ("person", "household", "benunit")},
            values={
                "age": [9, 40],
                "employment_income": [870, 785] if reform else [850, 778],
                "household_net_income": [870, 785] if reform else [850, 778],
            },
        )
    )
    data = simulation.output_dataset.data
    people = pd.DataFrame(data.person)
    if reverse:
        people = people.iloc[::-1]
    data.person = MicroDataFrame(people.set_axis(labels), weights="person_weight")
    return simulation


CHILD = dict(
    variable="household_net_income",
    entity="person",
    filter_variable="age",
    filter_variable_leq=17,
)


@pytest.mark.parametrize("labels", [[1, 0], [21, 13]])
@pytest.mark.parametrize("kind,expected", [("sum", 1700), ("mean", 850), ("count", 2)])
def test_child_income(labels, kind, expected):
    output = Aggregate(simulation=_two_people(labels), aggregate_type=kind, **CHILD)
    output.run()
    assert output.result == expected


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind,expected", [("sum", 40), ("mean", 20)])
def test_child_change(reverse, kind, expected):
    output = ChangeAggregate(
        baseline_simulation=_two_people([1, 0]),
        reform_simulation=_two_people([1, 0], reform=True, reverse=reverse),
        aggregate_type=kind,
        **CHILD,
    )
    output.run()
    assert output.result == expected


def test_mapped_filter_and_reordered_person_values():
    baseline = _two_people([21, 13])
    arguments = dict(
        variable="employment_income",
        aggregate_type="sum",
        filter_variable="household_net_income",
        filter_variable_geq=800,
    )
    total = Aggregate(simulation=baseline, **arguments)
    change = ChangeAggregate(
        baseline_simulation=baseline,
        reform_simulation=_two_people([0, 1], reform=True, reverse=True),
        **arguments,
    )
    total.run()
    change.run()
    assert total.result == 1700
    assert change.result == 40


def test_duplicate_source_ids():
    baseline = _two_people([1, 0])
    baseline.output_dataset.data.household["household_id"] = [1, 1]
    with pytest.raises(ValueError, match="household_id"):
        Aggregate(simulation=baseline, aggregate_type="mean", **CHILD).run()


@pytest.mark.parametrize("ids", [[1, 1], [1, 3], [1, None]])
def test_invalid_reform_ids(ids):
    reform = _two_people([0, 1], reform=True)
    reform.output_dataset.data.person["person_id"] = ids
    with pytest.raises(ValueError, match="person_id"):
        ChangeAggregate(
            baseline_simulation=_two_people([0, 1]),
            reform_simulation=reform,
            aggregate_type="sum",
            **CHILD,
        ).run()
