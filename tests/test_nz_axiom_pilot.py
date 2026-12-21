"""New Zealand Axiom pilot integration and source-stack contract tests.

Deterministic tests exercise the full PolicyEngine 3-entity dataset, weight
resolution through Frame, explicit NZ tax-year period bounds (tax-year start
year = 2026 for TY2026-27: 2026-04-01..2027-03-31), atomic collision-free HDF5
persistence (including literal "nan" strings, categoricals, exact Decimals,
nullable booleans, and unmanaged-content protection), full Simulation JSON
round-tripping with nested include/exclude filters, cache isolation across
countries, input & native-binary provenance hashing, and control rejection.
Set ``RUN_NZ_AXIOM_INTEGRATION=1`` to additionally execute the real source-only
stack against a checkout of ``TheAxiomFoundation/rulespec-nz``.
"""

import json
import os
import runpy
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame
from pydantic import BaseModel

from policyengine.core import Dynamic, Policy, RowFilterStrategy, Simulation
from policyengine.core import simulation as simulation_module
from policyengine.tax_benefit_models.nz import (
    ACC_EARNERS_LEVY_EXCLUDING_GST,
    ACC_EARNERS_LEVY_INCLUDING_GST,
    DEFAULT_NZ_MODULES,
    INCOME_TAX_BEFORE_CREDITS,
    NZ_MODULE_BINDINGS,
    AxiomNewZealandPilot,
    MicrocosmNewZealandDataset,
    NZModuleBinding,
    NZYearData,
    nz_tax_year_bounds,
)
from policyengine.tax_benefit_models.nz import model as nz_model_module

RULESPEC_ROOT = Path(
    os.environ.get("RULESPEC_NZ_ROOT", "~/TheAxiomFoundation/rulespec-nz")
).expanduser()
INCOMES = [0.0, 15_600.0, 53_500.0, 100_000.0]
HOUSEHOLD_WEIGHTS = [2.0, 5.0]
FAMILY_WEIGHTS = [2.0, 5.0]
PERSON_WEIGHTS = [2.0, 2.0, 5.0, 5.0]
SOURCE_METADATA = {
    "build_id": "microcosm-nz-test-build",
    "calibration": {"weight_kind": "calibrated", "target_count": 610},
}


def _make_test_provenance(modules):
    return {
        "rulespec": {
            "repository": "TheAxiomFoundation/rulespec-nz",
            "modules": {
                module_id: {
                    "path": NZ_MODULE_BINDINGS[module_id].rulespec_path,
                    "sha256": f"{idx + 1}" * 64,
                }
                for idx, module_id in enumerate(modules)
            },
            "new_zealand_tree_sha256": "9" * 64,
        },
        "runtime": {
            "microcosm_frame_version": "0.1.0",
            "microcosm_frame_tree_sha256": "3" * 64,
            "microcosm_axiom_adapter_sha256": "4" * 64,
            "axiom_python_version": "0.1.0",
            "axiom_python_sha256": "5" * 64,
            "axiom_dense_version": "0.1.0",
            "axiom_dense_sha256": "6" * 64,
        },
    }


class FakeWeightKind:
    CALIBRATED = "calibrated"


class FakeWeights:
    def __init__(self, *, values, kind):
        self.values = np.asarray(values, dtype=float)
        self.kind = kind


@dataclass(frozen=True)
class FakeAxiomPeriod:
    start: str
    end: str
    kind: str


class FakeFrame:
    latest = None

    def __init__(self, tables, schema, weights):
        self.tables = {name: table.copy() for name, table in tables.items()}
        self.schema = schema
        self.weights = weights
        self.resolved_entities = []
        type(self).latest = self

    def resolve_weights(self, entity):
        self.resolved_entities.append(entity)
        hh_ids = self.tables["household"]["household_id"].to_numpy()
        hh_w = pd.Series(self.weights["household"].values, index=hh_ids)
        if entity == "household":
            return self.weights["household"]
        if entity == "person":
            vals = (
                self.tables["person"]["person_household_id"]
                .map(hh_w)
                .to_numpy(dtype=float)
            )
            return FakeWeights(values=vals, kind=self.weights["household"].kind)
        if entity == "family":
            pairs = self.tables["person"][
                ["person_family_id", "person_household_id"]
            ].drop_duplicates()
            fam_to_hh = pairs.set_index("person_family_id")["person_household_id"]
            vals = (
                self.tables["family"]["family_id"]
                .map(fam_to_hh)
                .map(hh_w)
                .to_numpy(dtype=float)
            )
            return FakeWeights(values=vals, kind=self.weights["household"].kind)
        raise ValueError(f"Unknown entity {entity!r}")


class FakeAxiomEngine:
    instances = []

    def __init__(self, module, *, schema, rulespec_roots, periods, nesting):
        self.module = Path(module)
        self.schema = schema
        self.rulespec_roots = tuple(Path(root) for root in rulespec_roots)
        self.periods = dict(periods)
        self.nesting = dict(nesting)
        self.calls = []
        type(self).instances.append(self)

    def materialize(self, frame, variables, period):
        self.calls.append((list(variables), period))
        mod_posix = self.module.as_posix()
        if mod_posix.endswith("earners_levy.yaml"):
            earn = frame.tables["person"]["acc_earnings_for_earners_levy"].to_numpy(
                dtype=float
            )
            rate_incl = 0.0175 if period == 2026 else 0.0167
            rate_excl = 0.015217 if period == 2026 else 0.014522
            full = {
                ACC_EARNERS_LEVY_INCLUDING_GST: earn * rate_incl,
                ACC_EARNERS_LEVY_EXCLUDING_GST: earn * rate_excl,
            }
            return {v: full[v] for v in variables}
        if mod_posix.endswith("individual_income_tax.yaml"):
            ti = frame.tables["person"]["taxable_income"].to_numpy(dtype=float)
            return {INCOME_TAX_BEFORE_CREDITS: ti * 0.2}
        if mod_posix.endswith("family_scheme/tax_credits.yaml"):
            n_fam = len(frame.tables["family"])
            full = {
                "family_tax_credit_after_abatement": np.full(n_fam, 5000.0),
                "in_work_or_child_tax_credit_after_abatement": np.full(n_fam, 3000.0),
                "minimum_family_tax_credit": np.zeros(n_fam),
            }
            return {v: full[v] for v in variables}
        raise AssertionError(f"Unexpected fake module: {mod_posix}")


@pytest.fixture
def stub_rulespec_root(tmp_path):
    root = tmp_path / "rulespec-nz"
    for binding in NZ_MODULE_BINDINGS.values():
        module = root / binding.rulespec_path
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    return root


@pytest.fixture
def stub_source_runtime(monkeypatch, stub_rulespec_root):
    FakeFrame.latest = None
    FakeAxiomEngine.instances = []
    monkeypatch.setattr(
        nz_model_module,
        "_build_runtime_provenance",
        lambda _root, modules: _make_test_provenance(modules),
    )
    monkeypatch.setattr(
        nz_model_module,
        "_load_axiom_runtime",
        lambda: (
            FakeFrame,
            FakeWeightKind,
            FakeWeights,
            "current-microcosm-nz-schema",
            {"family": "household"},
            FakeAxiomEngine,
            FakeAxiomPeriod,
        ),
    )
    return stub_rulespec_root


@pytest.fixture
def nz_pilot_dataset(tmp_path):
    """Fixture with closed Microcosm-NZ columns plus categorical/nullable/decimal edge dtypes."""
    person = MicroDataFrame(
        pd.DataFrame(
            {
                "person_id": [1, 2, 3, 4],
                "person_household_id": [1, 1, 2, 2],
                "person_family_id": [10, 10, 20, 20],
                "age": [35, 2, 40, 38],
                "sex": pd.Categorical(["female", "male", "male", "female"]),
                "nullable_flag": pd.array([True, pd.NA, False, True], dtype="boolean"),
                "complete_flag": pd.array([True, False, True, False], dtype="boolean"),
                "acc_earnings_for_earners_levy": INCOMES,
                "person_weight": PERSON_WEIGHTS,
            }
        ),
        weights="person_weight",
    )
    family = MicroDataFrame(
        pd.DataFrame(
            {
                "family_id": [10, 20],
                "family_household_id": [1, 2],
                "family_income_exact": pd.Series(
                    [Decimal("50000.00"), Decimal("12345.67")], dtype=object
                ),
                "family_weight": FAMILY_WEIGHTS,
            }
        ),
        weights="family_weight",
    )
    household = MicroDataFrame(
        pd.DataFrame(
            {
                "household_id": [1, 2],
                "household_weight": HOUSEHOLD_WEIGHTS,
            }
        ),
        weights="household_weight",
    )
    path = tmp_path / "microcosm_nz_test.h5"
    MicrocosmNewZealandDataset(
        name="microcosm-nz-test",
        description="four-person two-family nonuniform-weight NZ fixture",
        filepath=str(path),
        year=2026,
        metadata=deepcopy(SOURCE_METADATA),
        data=NZYearData(person=person, family=family, household=household),
    ).save()
    return MicrocosmNewZealandDataset(
        name="microcosm-nz-test",
        description="four-person two-family nonuniform-weight NZ fixture",
        filepath=str(path),
        year=2026,
    )


def _run(
    dataset,
    *,
    rulespec_root,
    period=2026,
    modules=None,
    output_variables=None,
):
    kwargs = {"rulespec_root": str(rulespec_root), "period": period}
    if modules is not None:
        kwargs["modules"] = modules
    if output_variables is not None:
        kwargs["output_variables"] = output_variables
    version = AxiomNewZealandPilot(**kwargs)
    simulation = Simulation(dataset=dataset, tax_benefit_model_version=version)
    simulation.run()
    return simulation


def test_nz_tax_year_bounds_and_module_binding_contract():
    assert nz_tax_year_bounds(2026) == ("2026-04-01", "2027-03-31", "tax_year")
    assert nz_tax_year_bounds(2025) == ("2025-04-01", "2026-03-31", "tax_year")
    with pytest.raises(ValueError, match="integer"):
        nz_tax_year_bounds(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="range"):
        nz_tax_year_bounds(1800)

    assert issubclass(NZModuleBinding, BaseModel)
    assert "familyboost_tax_credit" not in NZ_MODULE_BINDINGS
    assert DEFAULT_NZ_MODULES == ("acc_earners_levy",)


def test_run_default_and_multi_module_records_input_provenance_and_resolves_frame_weights(
    nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    before = sha256(input_path.read_bytes()).hexdigest()

    default_sim = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=None,
    )
    assert default_sim.tax_benefit_model_version.modules == ["acc_earners_levy"]
    assert default_sim.output_dataset.year == 2026
    assert default_sim.output_dataset.policy_period == 2026
    assert default_sim.output_dataset.is_output_dataset is True
    assert FakeFrame.latest.resolved_entities == ["family", "person"]
    first_inputs_prov = default_sim.output_dataset.metadata["policyengine_axiom_runs"][
        -1
    ]["inputs"]
    assert first_inputs_prov["source_file_sha256"] == before
    assert len(first_inputs_prov["input_tables_sha256"]) == 64

    # Changing earnings must change effective in-memory input_tables_sha256.
    nz_pilot_dataset.load()
    nz_pilot_dataset.data.person["acc_earnings_for_earners_levy"] = [
        0.0,
        20_000.0,
        60_000.0,
        150_000.0,
    ]
    changed_sim = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2026,
    )
    second_inputs_prov = changed_sim.output_dataset.metadata["policyengine_axiom_runs"][
        -1
    ]["inputs"]
    assert (
        second_inputs_prov["input_tables_sha256"]
        != first_inputs_prov["input_tables_sha256"]
    )

    # Multi-module run across person + family entities.
    nz_pilot_dataset.data.person["taxable_income"] = INCOMES
    FakeAxiomEngine.instances = []
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2026,
        modules=["acc_earners_levy", "income_tax_schedule_1", "family_tax_credits"],
        output_variables={"family_tax_credits": ["family_tax_credit_after_abatement"]},
    )
    output = simulation.output_dataset

    assert sha256(input_path.read_bytes()).hexdigest() == before
    assert output.filepath is None
    assert len(FakeAxiomEngine.instances) == 3
    for eng in FakeAxiomEngine.instances:
        assert eng.schema == "current-microcosm-nz-schema"
        assert eng.nesting == {"family": "household"}
        assert eng.rulespec_roots == (stub_source_runtime.resolve(),)
        assert eng.periods == {
            2026: FakeAxiomPeriod(start="2026-04-01", end="2027-03-31", kind="tax_year")
        }

    assert float(output.data.person[INCOME_TAX_BEFORE_CREDITS].sum()) == pytest.approx(
        159_740.0
    )
    assert float(
        output.data.family["family_tax_credit_after_abatement"].sum()
    ) == pytest.approx(35_000.0)
    assert output.data.family["family_income_exact"].tolist() == [
        Decimal("50000.00"),
        Decimal("12345.67"),
    ]
    assert nz_pilot_dataset.metadata == SOURCE_METADATA

    simulation.save()
    with pytest.raises(ValueError, match="without a filepath"):
        output.save()
    assert sha256(input_path.read_bytes()).hexdigest() == before


def test_hdf5_preserves_literal_nan_strings_categoricals_decimals_and_unmanaged_content(
    monkeypatch, tmp_path, nz_pilot_dataset
):
    # Literal "nan" in plain string and CategoricalDtype, plus exact Decimal,
    # with NO missing nullable booleans.
    edge_path = tmp_path / "edge_dtypes.h5"
    MicrocosmNewZealandDataset(
        name="edge-dtypes",
        description="nan strings, categorical nan, and exact Decimals",
        filepath=str(edge_path),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [10, 20],
                        "note": ["nan", "valid"],
                        "label": pd.Categorical(["nan", "other"]),
                        "person_weight": [2.0, 3.0],
                    }
                ),
                weights="person_weight",
            ),
            family=MicroDataFrame(
                pd.DataFrame(
                    {
                        "family_id": [10, 20],
                        "amount": pd.Series(
                            [Decimal("50000.00"), Decimal("0.05")], dtype=object
                        ),
                        "family_weight": [2.0, 3.0],
                    }
                ),
                weights="family_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [2.0, 3.0]}),
                weights="household_weight",
            ),
        ),
    ).save()

    # Must contain ONLY the 4 canonical keys (no /person/meta/... sub-keys).
    with pd.HDFStore(edge_path, mode="r") as store:
        assert set(store.keys()) == {
            "/person",
            "/family",
            "/household",
            "/_time_period",
        }

    reloaded = MicrocosmNewZealandDataset(
        name="edge-dtypes",
        description="reload edge dtypes",
        filepath=str(edge_path),
        year=2026,
    )
    reloaded.load()
    assert reloaded.data.person["note"].tolist() == ["nan", "valid"]
    assert isinstance(reloaded.data.person["label"].dtype, pd.CategoricalDtype)
    assert reloaded.data.person["label"].tolist() == ["nan", "other"]
    assert reloaded.data.family["amount"].tolist() == [
        Decimal("50000.00"),
        Decimal("0.05"),
    ]
    assert all(isinstance(v, Decimal) for v in reloaded.data.family["amount"])

    # Additional HDF5 table (/calibration) and custom attribute (build_id) must
    # NOT be silently destroyed when saving a loaded dataset or overwriting.
    extra_path = tmp_path / "with_extra.h5"
    extra_path.write_bytes(edge_path.read_bytes())
    with pd.HDFStore(extra_path, mode="a") as store:
        store["calibration"] = pd.DataFrame({"target": [1.0]})
        store.get_storer("_time_period").attrs.build_id = "custom-build-42"
    before_extra = extra_path.read_bytes()

    loaded_extra = MicrocosmNewZealandDataset(
        name="with-extra",
        description="extra table and attr",
        filepath=str(extra_path),
        year=2026,
    )
    loaded_extra.load()
    with pytest.raises(ValueError, match="unmanaged tables or attributes"):
        loaded_extra.save()
    assert extra_path.read_bytes() == before_extra

    # Atomic save preserves an existing file byte-for-byte on write failure.
    path = Path(nz_pilot_dataset.filepath)
    before_bytes = path.read_bytes()
    nz_pilot_dataset.load()
    monkeypatch.setattr(
        "policyengine.tax_benefit_models.nz.datasets._put_nz_hdf_table",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(RuntimeError, match="boom"):
        nz_pilot_dataset.save()
    assert path.read_bytes() == before_bytes
    assert list(tmp_path.glob("*.tmp")) == []


def test_full_simulation_json_round_trip_filters_and_index_preservation(
    tmp_path, nz_pilot_dataset, stub_source_runtime
):
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2025,
    )
    output = simulation.output_dataset
    assert output.year == 2026
    assert output.policy_period == 2025
    assert output.is_output_dataset is True

    # Nested include/exclude filters must NEVER leak excluded population data.
    year_only = json.loads(simulation.model_dump_json(include={"dataset": {"year"}}))
    assert year_only == {"dataset": {"year": 2026}}

    without_data = json.loads(
        simulation.model_dump_json(
            exclude={"dataset": {"data"}, "output_dataset": {"data"}}
        )
    )
    assert "data" not in without_data["dataset"]
    assert "data" not in without_data["output_dataset"]
    assert without_data["output_dataset"]["policy_period"] == 2025
    assert without_data["output_dataset"]["is_output_dataset"] is True

    # Full Simulation.model_validate_json() round-trip must restore NZ types,
    # entity data, exact Decimals, metadata, policy_period, and execution guards.
    restored_sim = Simulation.model_validate_json(simulation.model_dump_json())
    assert isinstance(restored_sim.dataset, MicrocosmNewZealandDataset)
    assert isinstance(restored_sim.output_dataset, MicrocosmNewZealandDataset)
    assert isinstance(restored_sim.tax_benefit_model_version, AxiomNewZealandPilot)
    assert restored_sim.output_dataset.policy_period == 2025
    assert restored_sim.output_dataset.is_output_dataset is True
    assert restored_sim.output_dataset.metadata == output.metadata
    assert restored_sim.output_dataset.data.family["family_income_exact"].tolist() == [
        Decimal("50000.00"),
        Decimal("12345.67"),
    ]
    assert all(
        isinstance(v, Decimal)
        for v in restored_sim.output_dataset.data.family["family_income_exact"]
    )
    # Restored simulation must still execute and still reject unsupported controls.
    restored_sim.run()
    assert restored_sim.output_dataset.policy_period == 2025
    restored_with_extra = restored_sim.model_copy(
        update={"extra_variables": {"person": ["x"]}}
    )
    with pytest.raises(NotImplementedError, match="Simulation.extra_variables"):
        restored_with_extra.run()

    # Non-default DataFrame indexes must survive JSON round-trip so map_to_entity
    # preserves exact row ordering.
    fam_df = pd.DataFrame(
        {
            "family_id": [10, 20],
            "family_val": [50.0, 10.0],
            "family_weight": [2.0, 5.0],
        },
        index=pd.Index([44, 21], name="fam_idx"),
    )
    yr = NZYearData(
        person=MicroDataFrame(
            pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "p_val": [50.0, 10.0],
                    "person_weight": [2.0, 5.0],
                }
            ),
            weights="person_weight",
        ),
        family=MicroDataFrame(fam_df, weights="family_weight"),
        household=MicroDataFrame(
            pd.DataFrame({"household_id": [1, 2], "household_weight": [2.0, 5.0]}),
            weights="household_weight",
        ),
    )
    before_mapped = yr.map_to_entity("person", "family", columns=["p_val"])[
        "p_val"
    ].tolist()
    yr_restored = NZYearData.model_validate_json(yr.model_dump_json())
    assert yr_restored.family.index.tolist() == [44, 21]
    assert yr_restored.family.index.name == "fam_idx"
    after_mapped = yr_restored.map_to_entity("person", "family", columns=["p_val"])[
        "p_val"
    ].tolist()
    assert after_mapped == before_mapped

    # HDF5 round-trip preserves distinct years, is_output_dataset=True, and Decimals.
    output_path = tmp_path / "nz_output.h5"
    output.filepath = str(output_path)
    output.save()
    reloaded = MicrocosmNewZealandDataset(
        name=output.name,
        description=output.description,
        filepath=str(output_path),
        year=output.year,
    )
    reloaded.load()
    assert reloaded.year == 2026
    assert reloaded.policy_period == 2025
    assert reloaded.is_output_dataset is True
    assert reloaded.metadata == output.metadata
    assert reloaded.data.family["family_income_exact"].tolist() == [
        Decimal("50000.00"),
        Decimal("12345.67"),
    ]


def test_ensure_cache_isolation_across_periods_drift_and_other_countries(
    monkeypatch, nz_pilot_dataset, stub_source_runtime
):
    shared_id = "shared-nz-cross-country-id"
    simulation_module._cache.clear()

    v2026 = AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=2026)
    sim = Simulation(
        id=shared_id,
        dataset=nz_pilot_dataset,
        tax_benefit_model_version=v2026,
    )
    sim.ensure()
    assert sim.output_dataset.policy_period == 2026
    # NZ pilot must NOT pollute the shared in-memory Simulation cache so another
    # country simulation with the same explicit id can never receive NZ results.
    assert simulation_module._cache.get(shared_id) is None

    v2025 = AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=2025)
    sim_2025 = Simulation(
        id=shared_id,
        dataset=nz_pilot_dataset,
        tax_benefit_model_version=v2025,
    )
    sim_2025.ensure()
    assert sim_2025.output_dataset.policy_period == 2025
    assert float(
        sim_2025.output_dataset.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].iloc[-1]
    ) == pytest.approx(1670.0)

    # Provenance drift fails closed on ensure().
    changed = _make_test_provenance(v2025.modules)
    changed["rulespec"]["new_zealand_tree_sha256"] = "e" * 64
    monkeypatch.setattr(
        nz_model_module,
        "_build_runtime_provenance",
        lambda _root, _modules: changed,
    )
    with pytest.raises(RuntimeError, match="changed after"):
        Simulation(
            id=shared_id,
            dataset=nz_pilot_dataset,
            tax_benefit_model_version=v2025,
        ).ensure()


def test_run_rejects_unsupported_controls_and_persisted_output_dataset_reuse(
    tmp_path, nz_pilot_dataset, stub_source_runtime
):
    version = AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=2026)

    with pytest.raises(NotImplementedError, match="Simulation.policy"):
        Simulation(
            dataset=nz_pilot_dataset,
            tax_benefit_model_version=version,
            policy=Policy(name="test-reform"),
        ).run()

    with pytest.raises(NotImplementedError, match="Simulation.dynamic"):
        Simulation(
            dataset=nz_pilot_dataset,
            tax_benefit_model_version=version,
            dynamic=Dynamic(name="test-dynamic"),
        ).run()

    with pytest.raises(NotImplementedError, match="Simulation.scoping_strategy"):
        Simulation(
            dataset=nz_pilot_dataset,
            tax_benefit_model_version=version,
            scoping_strategy=RowFilterStrategy(
                variable_name="household_id", variable_value=1
            ),
        ).run()

    with pytest.raises(NotImplementedError, match="Simulation.extra_variables"):
        Simulation(
            dataset=nz_pilot_dataset,
            tax_benefit_model_version=version,
            extra_variables={"person": ["some_extra_var"]},
        ).run()

    # In-memory output dataset reuse must fail.
    first_output = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2026,
    ).output_dataset
    with pytest.raises(ValueError, match="derived output dataset"):
        _run(first_output, rulespec_root=stub_source_runtime, period=2025)

    # Persisted output dataset reopened lazily (data=None, is_output_dataset=False
    # before load) must ALSO fail after lazy load() restores is_output_dataset=True.
    saved_output_path = tmp_path / "persisted_output.h5"
    first_output.filepath = str(saved_output_path)
    first_output.save()
    lazy_reopened = MicrocosmNewZealandDataset(
        name="persisted-output",
        description="reopened saved output",
        filepath=str(saved_output_path),
        year=2026,
    )
    assert lazy_reopened.is_output_dataset is False
    with pytest.raises(ValueError, match="derived output dataset"):
        _run(lazy_reopened, rulespec_root=stub_source_runtime, period=2025)


def test_dataset_validation_enforces_frame_invariants_codecs_and_strict_period(
    tmp_path, nz_pilot_dataset
):
    mislabeled = MicrocosmNewZealandDataset(
        name=nz_pilot_dataset.name,
        description=nz_pilot_dataset.description,
        filepath=nz_pilot_dataset.filepath,
        year=2025,
    )
    with pytest.raises(ValueError, match="period mismatch"):
        mislabeled.load()

    # Missing, float (including 2026.0), multi-row, and DataFrame _time_period must fail.
    for label, period_obj in (
        ("missing", None),
        ("float_exact", pd.Series([2026.0])),
        ("fractional", pd.Series([2026.9])),
        ("multirow", pd.Series([2026, 2027])),
        ("dataframe", pd.DataFrame({"year": [2026]})),
    ):
        bad_h5 = tmp_path / f"bad_period_{label}.h5"
        with pd.HDFStore(bad_h5, mode="w") as store:
            store["person"] = pd.DataFrame(
                {"person_id": [1], "person_household_id": [1], "person_family_id": [10]}
            )
            store["family"] = pd.DataFrame({"family_id": [10]})
            store["household"] = pd.DataFrame(
                {"household_id": [1], "household_weight": [1.0]}
            )
            if period_obj is not None:
                store.put("_time_period", period_obj, format="table")
        ds = MicrocosmNewZealandDataset(
            name=f"bad-{label}",
            description="invalid _time_period",
            filepath=str(bad_h5),
            year=2026,
        )
        with pytest.raises(ValueError, match="_time_period"):
            ds.load()

    # Malformed nullable-boolean codec version or non-boolean strings ("False") must fail.
    bad_codec_h5 = tmp_path / "bad_bool_codec.h5"
    with pd.HDFStore(bad_codec_h5, mode="w") as store:
        store.put(
            "person",
            pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "flag": pd.Series(["False", "True"], dtype=object),
                }
            ),
            format="fixed",
        )
        store.get_storer("person").attrs._microcosm_frame_table_codec = json.dumps(
            {"codec_version": 1, "nullable_boolean_columns": ["flag"]}
        )
        store.put("family", pd.DataFrame({"family_id": [10, 20]}), format="fixed")
        store.put(
            "household",
            pd.DataFrame({"household_id": [1, 2], "household_weight": [1.0, 1.0]}),
            format="fixed",
        )
        store.put("_time_period", pd.Series([2026], dtype="int64"), format="table")
    with pytest.raises(ValueError, match="non-boolean value"):
        MicrocosmNewZealandDataset(
            name="bad-bool",
            description="string in nullable bool column",
            filepath=str(bad_codec_h5),
            year=2026,
        ).load()

    # Duplicate non-structural column across entities (person.age and family.age) must fail.
    dup_col = MicrocosmNewZealandDataset(
        name="dup-col",
        description="duplicate age column across person and family",
        filepath=str(tmp_path / "dup_col.h5"),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_family_id": [10],
                        "age": [30],
                    }
                )
            ),
            family=MicroDataFrame(pd.DataFrame({"family_id": [10], "age": [30]})),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1], "household_weight": [1.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="appears on multiple entities"):
        dup_col.save()

    # Empty family even with explicit family_household_id must fail.
    empty_fam = MicrocosmNewZealandDataset(
        name="empty-family",
        description="empty family with explicit family_household_id",
        filepath=str(tmp_path / "empty_fam.h5"),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_family_id": [10],
                    }
                )
            ),
            family=MicroDataFrame(
                pd.DataFrame({"family_id": [10, 20], "family_household_id": [1, 1]})
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1], "household_weight": [700.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="empty family_id"):
        empty_fam.save()

    # Unsorted group IDs and all-zero household weights must fail.
    unsorted_hh = MicrocosmNewZealandDataset(
        name="unsorted-hh",
        description="unsorted household_id",
        filepath=str(tmp_path / "unsorted_hh.h5"),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [2, 1],
                        "person_family_id": [10, 20],
                    }
                )
            ),
            family=MicroDataFrame(pd.DataFrame({"family_id": [10, 20]})),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [2, 1], "household_weight": [2.0, 5.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="strictly increasing"):
        unsorted_hh.save()

    zero_wt = MicrocosmNewZealandDataset(
        name="zero-weight",
        description="all-zero household weights",
        filepath=str(tmp_path / "zero_wt.h5"),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_family_id": [10],
                    }
                )
            ),
            family=MicroDataFrame(pd.DataFrame({"family_id": [10]})),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1], "household_weight": [0.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="strictly positive sum"):
        zero_wt.save()


def test_model_validation_and_provenance_drift_refusal(
    monkeypatch, nz_pilot_dataset, stub_source_runtime
):
    with pytest.raises(ValueError, match="at least one module"):
        AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), modules=[])
    with pytest.raises(ValueError, match="range"):
        AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=1800)
    with pytest.raises(ValueError, match="Unknown New Zealand module"):
        AxiomNewZealandPilot(
            rulespec_root=str(stub_source_runtime), modules=["nonexistent"]
        )
    with pytest.raises(ValueError, match="Duplicate New Zealand module"):
        AxiomNewZealandPilot(
            rulespec_root=str(stub_source_runtime),
            modules=["acc_earners_levy", "acc_earners_levy"],
        )
    with pytest.raises(ValueError, match="not in modules"):
        AxiomNewZealandPilot(
            rulespec_root=str(stub_source_runtime),
            modules=["acc_earners_levy"],
            output_variables={"income_tax_schedule_1": [INCOME_TAX_BEFORE_CREDITS]},
        )

    version = AxiomNewZealandPilot(
        rulespec_root=str(stub_source_runtime),
        period=2026,
    )
    assert version.version.startswith("rulespec-nz@999999999999+runtime@")
    assert version.id == f"{nz_model_module.nz_model.id}@{version.version}"

    changed = _make_test_provenance(version.modules)
    changed["rulespec"]["new_zealand_tree_sha256"] = "f" * 64
    monkeypatch.setattr(
        nz_model_module,
        "_build_runtime_provenance",
        lambda _root, _modules: changed,
    )
    simulation = Simulation(dataset=nz_pilot_dataset, tax_benefit_model_version=version)
    with pytest.raises(RuntimeError, match="changed after"):
        simulation.run()


def test_rulespec_tree_package_and_native_extension_digests(monkeypatch, tmp_path):
    first = tmp_path / "nz" / "a.yaml"
    second = tmp_path / "nz" / "nested" / "b.yml"
    second.parent.mkdir(parents=True)
    first.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    second.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    initial = nz_model_module._rulespec_tree_sha256(tmp_path)
    second.write_text("format: rulespec/v1\nrules: [changed]\n", encoding="utf-8")
    assert nz_model_module._rulespec_tree_sha256(tmp_path) != initial

    # Maturin package layout (__init__.py shim + compiled .so binary).
    wheel_pkg = tmp_path / "axiom_rules_engine_dense"
    wheel_pkg.mkdir()
    (wheel_pkg / "__init__.py").write_text(
        "from .axiom_rules_engine_dense import *\n", encoding="utf-8"
    )
    so_file = wheel_pkg / "axiom_rules_engine_dense.cpython-314-darwin.so"
    so_file.write_bytes(b"\x7fELF-binary-v1")
    monkeypatch.setattr(
        nz_model_module,
        "find_spec",
        lambda _name: SimpleNamespace(
            origin=str(wheel_pkg / "__init__.py"),
            submodule_search_locations=[str(wheel_pkg)],
        ),
    )
    digest_v1 = nz_model_module._native_extension_sha256("axiom_rules_engine_dense")
    so_file.write_bytes(b"\x7fELF-binary-v2-rebuilt")
    digest_v2 = nz_model_module._native_extension_sha256("axiom_rules_engine_dense")
    assert digest_v2 != digest_v1

    so_file.unlink()
    with pytest.raises(ImportError, match="no compiled extension binary"):
        nz_model_module._native_extension_sha256("axiom_rules_engine_dense")

    # Direct single-file .so layout.
    direct_so = tmp_path / "axiom_rules_engine_dense.cpython-314-darwin.so"
    direct_so.write_bytes(b"direct-binary-v1")
    monkeypatch.setattr(
        nz_model_module,
        "find_spec",
        lambda _name: SimpleNamespace(
            origin=str(direct_so),
            submodule_search_locations=None,
        ),
    )
    direct_v1 = nz_model_module._native_extension_sha256("axiom_rules_engine_dense")
    direct_so.write_bytes(b"direct-binary-v2")
    direct_v2 = nz_model_module._native_extension_sha256("axiom_rules_engine_dense")
    assert direct_v2 != direct_v1


def test_new_zealand_example_script_runs_with_stubbed_runtime(monkeypatch):
    import policyengine.tax_benefit_models.nz as nz_pkg

    monkeypatch.setenv("MICROCOSM_NZ_DATASET", "microcosm_nz_2026.h5")
    monkeypatch.setenv("RULESPEC_NZ_ROOT", "test-rules")
    dataset_type = Mock()
    model_type = Mock(return_value=SimpleNamespace(version="test-nz-model"))
    output = SimpleNamespace(
        year=2026,
        policy_period=2026,
        data=SimpleNamespace(
            person={
                ACC_EARNERS_LEVY_INCLUDING_GST: np.asarray([1750.0]),
                ACC_EARNERS_LEVY_EXCLUDING_GST: np.asarray([1521.7]),
            }
        ),
    )
    simulation = Mock(output_dataset=output)
    monkeypatch.setattr(nz_pkg, "MicrocosmNewZealandDataset", dataset_type)
    monkeypatch.setattr(nz_pkg, "AxiomNewZealandPilot", model_type)
    monkeypatch.setattr(simulation_module, "Simulation", Mock(return_value=simulation))

    runpy.run_path(
        Path(__file__).resolve().parents[1] / "examples/new_zealand_axiom_pilot.py"
    )
    assert dataset_type.call_args.kwargs["filepath"] == "microcosm_nz_2026.h5"
    assert dataset_type.call_args.kwargs["year"] == 2026
    assert model_type.call_args.kwargs["period"] == 2026
    simulation.run.assert_called_once_with()


def test_current_microcosm_frame_accepts_nz_weight_and_nesting_contract():
    microcosm_frame = pytest.importorskip(
        "microcosm.frame",
        reason="microcosm-frame is an unpublished source dependency",
    )
    from microcosm.frame.adapters.axiom import NZ_NESTING, NZ_SCHEMA

    person = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4],
            "person_household_id": [1, 1, 2, 2],
            "person_family_id": [10, 10, 20, 20],
        }
    )
    family = pd.DataFrame({"family_id": [10, 20]})
    household = pd.DataFrame({"household_id": [1, 2]})
    weights = {
        "household": microcosm_frame.Weights(
            values=np.asarray(HOUSEHOLD_WEIGHTS),
            kind=microcosm_frame.WeightKind.CALIBRATED,
        )
    }
    frame = microcosm_frame.Frame(
        {"person": person, "family": family, "household": household},
        NZ_SCHEMA,
        weights,
    )
    assert dict(NZ_NESTING) == {"family": "household"}
    np.testing.assert_array_equal(
        frame.resolve_weights("family").values, FAMILY_WEIGHTS
    )
    np.testing.assert_array_equal(
        frame.resolve_weights("person").values, PERSON_WEIGHTS
    )


def test_saved_dataset_matches_current_axiom_hdf5_layout_with_and_without_null_bools(
    tmp_path, nz_pilot_dataset
):
    pytest.importorskip(
        "microcosm.frame",
        reason="microcosm-frame is an unpublished source dependency",
    )
    from microcosm.frame.adapters.axiom import AxiomEntityTableDataset

    # Case 1: dataset with missing nullable booleans + categoricals + Decimals.
    current = AxiomEntityTableDataset(file_path=nz_pilot_dataset.filepath)
    assert current.time_period == 2026
    assert set(current.tables) == {"person", "family", "household"}
    assert "person_weight" not in current.tables["person"]
    assert "family_weight" not in current.tables["family"]
    assert current.tables["household"]["household_weight"].tolist() == HOUSEHOLD_WEIGHTS

    # Case 2: ordinary categorical dataset with NO missing nullable booleans
    # must ALSO reopen cleanly in AxiomEntityTableDataset (no /person/meta keys).
    cat_only_path = tmp_path / "cat_only.h5"
    MicrocosmNewZealandDataset(
        name="cat-only",
        description="categorical without missing booleans",
        filepath=str(cat_only_path),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [10, 20],
                        "sex": pd.Categorical(["female", "male"]),
                        "person_weight": [2.0, 5.0],
                    }
                ),
                weights="person_weight",
            ),
            family=MicroDataFrame(
                pd.DataFrame({"family_id": [10, 20], "family_weight": [2.0, 5.0]}),
                weights="family_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [2.0, 5.0]}),
                weights="household_weight",
            ),
        ),
    ).save()
    reopened = AxiomEntityTableDataset(file_path=cat_only_path)
    assert reopened.time_period == 2026
    assert set(reopened.tables) == {"person", "family", "household"}


@pytest.mark.skipif(
    os.environ.get("RUN_NZ_AXIOM_INTEGRATION") != "1",
    reason=(
        "set RUN_NZ_AXIOM_INTEGRATION=1 with compatible microcosm-frame, "
        "axiom-rules-engine, dense extension, and rulespec-nz source checkouts"
    ),
)
def test_real_source_stack_computes_nz_acc_and_income_tax(nz_pilot_dataset):
    nz_pilot_dataset.load()
    nz_pilot_dataset.data.person["taxable_income"] = INCOMES
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=RULESPEC_ROOT,
        period=2026,
        modules=["acc_earners_levy", "income_tax_schedule_1"],
    )
    person = pd.DataFrame(simulation.output_dataset.data.person)
    tax = person[INCOME_TAX_BEFORE_CREDITS].to_numpy()
    acc = person[ACC_EARNERS_LEVY_INCLUDING_GST].to_numpy()

    np.testing.assert_allclose(tax, [0.0, 1638.0, 8270.5, 22877.5], atol=1e-6)
    np.testing.assert_allclose(acc, [0.0, 273.0, 936.25, 1750.0], atol=1e-6)
