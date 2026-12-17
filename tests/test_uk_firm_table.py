"""A UK dataset's firm table and calculate_household's firms.

policyengine-uk's firm entity is a root entity: a population of its own, with
no members. The tests of tables, files and refusals run on any
policyengine-uk; the calculations are skipped unless the installed
policyengine-uk has a root ``firm`` entity.
"""

import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.tax_benefit_models.uk.datasets import (
    DEFAULT_FIRM_WEIGHT,
    PolicyEngineUKDataset,
    UKYearData,
    firm_table,
)


def _table(columns: dict, weights: str) -> MicroDataFrame:
    return MicroDataFrame(pd.DataFrame(columns), weights=weights)


def _household_tables() -> dict[str, MicroDataFrame]:
    """Two single-person households with the columns policyengine-uk
    projects (region, council tax, tenure and rent)."""
    return {
        "person": _table(
            {
                "person_id": [1, 2],
                "person_benunit_id": [1, 2],
                "person_household_id": [1, 2],
                "person_weight": [10.0, 10.0],
                "age": [40, 30],
                "employment_income": [30_000.0, 50_000.0],
            },
            "person_weight",
        ),
        "benunit": _table(
            {"benunit_id": [1, 2], "benunit_weight": [10.0, 10.0]}, "benunit_weight"
        ),
        "household": _table(
            {
                "household_id": [1, 2],
                "household_weight": [10.0, 10.0],
                "region": ["LONDON", "WALES"],
                "council_tax": [1_500.0, 1_200.0],
                "tenure_type": ["RENT_PRIVATELY", "OWNED_OUTRIGHT"],
                "rent": [12_000.0, 0.0],
            },
            "household_weight",
        ),
    }


def _firms(ids=(7, 8, 9)) -> MicroDataFrame:
    profits = {7: 10_000.0, 8: 100_000.0, 9: 1_000_000.0}
    weights = {7: 100.0, 8: 50.0, 9: 2.0}
    return firm_table(
        pd.DataFrame(
            {
                "firm_id": list(ids),
                "firm_weight": [weights[i] for i in ids],
                "firm_taxable_trading_profit": [profits[i] for i in ids],
            }
        )
    )


def _dataset(*, firm=None, year=2026, filepath=None, **kwargs) -> PolicyEngineUKDataset:
    return PolicyEngineUKDataset(
        id="firms",
        name="firms",
        description="Households and firms",
        filepath=filepath,
        year=year,
        data=UKYearData(**_household_tables(), firm=firm),
        **kwargs,
    )


# --- Tables and files: any policyengine-uk -------------------------------


def test_entity_data_includes_the_firm_table_only_when_there_is_one():
    assert sorted(UKYearData(**_household_tables()).entity_data) == [
        "benunit",
        "household",
        "person",
    ]
    assert sorted(UKYearData(**_household_tables(), firm=_firms()).entity_data) == [
        "benunit",
        "firm",
        "household",
        "person",
    ]


def test_firm_table_weights_by_firm_weight_and_defaults_it():
    weighted = firm_table(pd.DataFrame({"firm_id": [1, 2], "firm_weight": [3.0, 4.0]}))
    unweighted = firm_table(pd.DataFrame({"firm_id": [1, 2]}))

    assert weighted.weights.tolist() == [3.0, 4.0]
    assert unweighted["firm_weight"].tolist() == [DEFAULT_FIRM_WEIGHT] * 2
    assert unweighted.weights.tolist() == [DEFAULT_FIRM_WEIGHT] * 2
    assert firm_table(None) is None


def test_a_firm_table_round_trips_through_a_file(tmp_path):
    dataset = _dataset(firm=_firms(), filepath=str(tmp_path / "firms.h5"))
    dataset.save()

    loaded = PolicyEngineUKDataset(
        id="firms",
        name="firms",
        description="Households and firms",
        filepath=str(tmp_path / "firms.h5"),
        year=2026,
    )

    pd.testing.assert_frame_equal(
        pd.DataFrame(loaded.data.firm), pd.DataFrame(dataset.data.firm)
    )
    assert loaded.data.firm.weights.tolist() == [100.0, 50.0, 2.0]
    assert "firms=3" in repr(loaded)


def test_a_file_without_firms_loads_without_a_firm_table(tmp_path):
    _dataset(filepath=str(tmp_path / "households.h5")).save()

    loaded = PolicyEngineUKDataset(
        id="households",
        name="households",
        description="Households",
        filepath=str(tmp_path / "households.h5"),
        year=2026,
    )

    assert loaded.data.firm is None
    assert "firms=" not in repr(loaded)


def test_data_year_firm_tables_round_trip_through_a_file(tmp_path):
    dataset = _dataset(
        firm=_firms(),
        year=2027,
        filepath=str(tmp_path / "projected.h5"),
        data_year=2026,
        data_year_data=UKYearData(**_household_tables(), firm=_firms()),
    )
    dataset.save()

    loaded = PolicyEngineUKDataset(
        id="projected",
        name="projected",
        description="Projected",
        filepath=str(tmp_path / "projected.h5"),
        year=2027,
    )

    assert loaded.data_year_data.firm["firm_id"].tolist() == [7, 8, 9]


def test_firm_argument_is_left_out_without_firms():
    from policyengine.tax_benefit_models.uk.model import _firm_argument

    assert _firm_argument(None) == {}
    assert list(_firm_argument(_firms())) == ["firm"]


def test_observed_firms_are_matched_to_the_simulated_firms_by_id():
    from policyengine.tax_benefit_models.uk.model import _match_firms

    matched = _match_firms(
        _firms((7, 8, 9)),
        _firms((9, 7, 8)),
        dataset_id="d",
        data_year=2026,
        year=2027,
    )

    assert matched["firm_id"].tolist() == [9, 7, 8]
    assert _match_firms(None, None, dataset_id="d", data_year=2026, year=2027) is None


@pytest.mark.parametrize(
    ("observed", "simulated", "message"),
    [
        (_firms(), None, "gives a firm table for 2026 but not for 2027"),
        (None, _firms(), "gives a firm table for 2027 but not for 2026"),
        (_firms((7, 8)), _firms((7, 9)), "1 firm record"),
    ],
    ids=["observed-only", "simulated-only", "unknown-firm"],
)
def test_projected_firm_tables_that_do_not_match_are_refused(
    observed, simulated, message
):
    from policyengine.tax_benefit_models.uk.model import _match_firms

    with pytest.raises(ValueError, match=message):
        _match_firms(observed, simulated, dataset_id="d", data_year=2026, year=2027)


def test_firm_tables_without_ids_must_give_the_same_number_of_firms():
    from policyengine.tax_benefit_models.uk.model import _match_firms

    observed = firm_table(pd.DataFrame({"firm_weight": [1.0, 2.0]}))
    simulated = firm_table(pd.DataFrame({"firm_weight": [1.0]}))

    with pytest.raises(ValueError, match="give 2 and 1 firms"):
        _match_firms(observed, simulated, dataset_id="d", data_year=2026, year=2027)


def test_regional_scoping_refuses_a_dataset_with_firms():
    pytest.importorskip("policyengine_uk")
    import policyengine as pe
    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy

    simulation = Simulation(
        dataset=_dataset(firm=_firms()),
        tax_benefit_model_version=pe.uk.model,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="LONDON"
        ),
    )

    with pytest.raises(ValueError, match="regional scoping is not defined for firms"):
        pe.uk.model.run(simulation)


def test_household_firm_variables_need_firms():
    pytest.importorskip("policyengine_uk")
    from policyengine.tax_benefit_models.uk.household import _without_firm_columns

    assert _without_firm_columns(
        {"person": ["age"], "firm": ["firm_id"]}, {"person": ["age"]}
    ) == {"person": ["age"]}
    with pytest.raises(ValueError, match="no firms were passed"):
        _without_firm_columns({"firm": ["firm_id"]}, {"firm": ["corporation_tax"]})


# --- Calculations: a policyengine-uk with a root firm entity -------------


def _uk_model_with_firms():
    pytest.importorskip("policyengine_uk")
    import policyengine as pe

    if not pe.uk.model.has_firms:
        pytest.skip("the installed policyengine-uk has no root firm entity")
    return pe


def test_calculate_household_refuses_firms_without_a_firm_entity():
    pytest.importorskip("policyengine_uk")
    import policyengine as pe

    if pe.uk.model.has_firms:
        pytest.skip("the installed policyengine-uk has firms")
    with pytest.raises(ValueError, match="has no firms"):
        pe.uk.calculate_household(people=[{"age": 40}], firms=[{}], year=2026)


def test_calculate_household_returns_each_firms_results_in_order():
    pe = _uk_model_with_firms()

    result = pe.uk.calculate_household(
        people=[{"age": 40, "employment_income": 30_000}],
        firms=[
            {"firm_taxable_trading_profit": 100_000},
            {"firm_taxable_trading_profit": 1_000_000},
        ],
        year=2026,
        extra_variables=["corporation_tax"],
    )

    # Marginal relief on £100k: 25% less 3/200 of (£250k - £100k).
    assert [firm.corporation_tax for firm in result.firm] == [22_750.0, 250_000.0]
    assert set(result.firm[0]) == {"firm_id", "firm_weight", "corporation_tax"}


def test_calculate_household_has_no_firm_results_without_firms():
    pe = _uk_model_with_firms()

    result = pe.uk.calculate_household(people=[{"age": 40}], year=2026)

    assert "firm" not in result


def test_a_dataset_with_firms_outputs_a_weighted_firm_table():
    pe = _uk_model_with_firms()
    from policyengine.core import Simulation

    simulation = Simulation(
        dataset=_dataset(firm=_firms()),
        tax_benefit_model_version=pe.uk.model,
        extra_variables={"firm": ["corporation_tax"]},
    )
    pe.uk.model.run(simulation)

    firms = simulation.output_dataset.data.firm
    assert firms["firm_id"].tolist() == [7, 8, 9]
    # 19% on £10k, marginal relief on £100k, 25% on £1m.
    assert firms["corporation_tax"].tolist() == [1_900.0, 22_750.0, 250_000.0]
    assert firms["corporation_tax"].sum() == 100 * 1_900 + 50 * 22_750 + 2 * 250_000


def test_a_dataset_without_firms_outputs_no_firm_table():
    pe = _uk_model_with_firms()
    from policyengine.core import Simulation

    simulation = Simulation(dataset=_dataset(), tax_benefit_model_version=pe.uk.model)
    pe.uk.model.run(simulation)

    assert simulation.output_dataset.data.firm is None


def test_firm_extra_variables_need_a_firm_table():
    pe = _uk_model_with_firms()
    from policyengine.core import Simulation

    simulation = Simulation(
        dataset=_dataset(),
        tax_benefit_model_version=pe.uk.model,
        extra_variables={"firm": ["corporation_tax"]},
    )

    with pytest.raises(ValueError, match="has no firm table"):
        pe.uk.model.run(simulation)


def test_a_projected_dataset_takes_its_firms_from_the_observed_year():
    pe = _uk_model_with_firms()
    from policyengine.core import Simulation

    simulation = Simulation(
        dataset=_dataset(
            firm=_firms((9, 7, 8)),
            year=2027,
            data_year=2026,
            data_year_data=UKYearData(**_household_tables(), firm=_firms()),
        ),
        tax_benefit_model_version=pe.uk.model,
        extra_variables={"firm": ["corporation_tax"]},
    )
    pe.uk.model.run(simulation)

    firms = simulation.output_dataset.data.firm
    assert firms["firm_id"].tolist() == [9, 7, 8]
    assert firms["corporation_tax"].tolist() == [250_000.0, 1_900.0, 22_750.0]
