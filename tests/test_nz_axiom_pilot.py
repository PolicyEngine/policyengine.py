"""New Zealand Axiom pilot integration and source-stack contract tests.

Deterministic tests exercise the full PolicyEngine 3-entity dataset, weight
inheritance, explicit NZ tax-year period bounds (tax-year start year = 2026
for TY2026-27: 2026-04-01..2027-03-31), atomic HDF5 persistence with
categorical and nullable-boolean columns, multi-module execution, control
rejection, cache-bypass/provenance enforcement, JSON round-tripping, and
native-extension provenance hashing in ordinary CI using a strict runtime
double at the unpublished Microcosm/Axiom boundary. Set
``RUN_NZ_AXIOM_INTEGRATION=1`` to additionally execute the real source-only
stack against a checkout of ``TheAxiomFoundation/rulespec-nz``.
"""

import json
import os
import runpy
from copy import deepcopy
from dataclasses import dataclass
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
        type(self).latest = self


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
            # Period-sensitive fake rate so cache/period regressions are observable.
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
    """Fixture matching Microcosm's closed NZ export columns + categorical/nullable dtypes."""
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
    # Matches Microcosm NZ export_contract.json: 2026 -> TY2026-27 (2026-04-01..2027-03-31).
    assert nz_tax_year_bounds(2026) == ("2026-04-01", "2027-03-31", "tax_year")
    assert nz_tax_year_bounds(2025) == ("2025-04-01", "2026-03-31", "tax_year")
    with pytest.raises(ValueError, match="integer"):
        nz_tax_year_bounds(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="range"):
        nz_tax_year_bounds(1800)

    # Exported module-binding descriptor is a frozen Pydantic model, and
    # quarterly FamilyBoost is not bound under annual tax-year bounds.
    assert issubclass(NZModuleBinding, BaseModel)
    assert "familyboost_tax_credit" not in NZ_MODULE_BINDINGS
    assert DEFAULT_NZ_MODULES == ("acc_earners_levy",)


def test_run_default_and_multi_module_preserves_input_weights_and_metadata(
    nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    before = sha256(input_path.read_bytes()).hexdigest()

    # Default run executes directly over closed Microcosm-NZ export columns
    # without needing person.taxable_income.
    default_sim = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=None,
    )
    assert default_sim.tax_benefit_model_version.modules == ["acc_earners_levy"]
    assert default_sim.output_dataset.year == 2026
    assert default_sim.output_dataset.policy_period == 2026
    assert default_sim.output_dataset.is_output_dataset is True
    assert sha256(input_path.read_bytes()).hexdigest() == before

    # Multi-module run across person + family entities.
    nz_pilot_dataset.load()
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
    assert output.year == 2026
    assert output.policy_period == 2026
    assert len(FakeAxiomEngine.instances) == 3
    for eng in FakeAxiomEngine.instances:
        assert eng.schema == "current-microcosm-nz-schema"
        assert eng.nesting == {"family": "household"}
        assert eng.rulespec_roots == (stub_source_runtime.resolve(),)
        assert eng.periods == {
            2026: FakeAxiomPeriod(start="2026-04-01", end="2027-03-31", kind="tax_year")
        }

    frame = FakeFrame.latest
    assert frame.schema == "current-microcosm-nz-schema"
    assert set(frame.tables) == {"person", "family", "household"}
    assert "person_weight" not in frame.tables["person"]
    assert "family_weight" not in frame.tables["family"]
    assert "household_weight" not in frame.tables["household"]
    np.testing.assert_array_equal(frame.weights["household"].values, HOUSEHOLD_WEIGHTS)
    assert frame.weights["household"].kind == FakeWeightKind.CALIBRATED

    # Weighted person sum of 20% income tax:
    # (0*2 + 3120*2 + 10700*5 + 20000*5) = 159,740.
    assert float(output.data.person[INCOME_TAX_BEFORE_CREDITS].sum()) == pytest.approx(
        159_740.0
    )
    # Weighted family sum of FTC: 5000*2 + 5000*5 = 35,000.
    assert float(
        output.data.family["family_tax_credit_after_abatement"].sum()
    ) == pytest.approx(35_000.0)
    np.testing.assert_array_equal(output.data.person["person_weight"], PERSON_WEIGHTS)
    np.testing.assert_array_equal(output.data.family["family_weight"], FAMILY_WEIGHTS)
    assert isinstance(output.data.person["sex"].dtype, pd.CategoricalDtype)
    assert isinstance(output.data.person["nullable_flag"].dtype, pd.BooleanDtype)
    assert pd.isna(output.data.person["nullable_flag"].iloc[1])

    run_metadata = output.metadata["policyengine_axiom_runs"][-1]
    assert run_metadata["tax_year_bounds"] == {
        "start": "2026-04-01",
        "end": "2027-03-31",
        "kind": "tax_year",
    }
    assert nz_pilot_dataset.metadata == SOURCE_METADATA

    simulation.save()
    with pytest.raises(ValueError, match="without a filepath"):
        output.save()
    assert sha256(input_path.read_bytes()).hexdigest() == before


def test_atomic_save_preserves_existing_file_on_failure(
    monkeypatch, tmp_path, nz_pilot_dataset
):
    path = Path(nz_pilot_dataset.filepath)
    before_bytes = path.read_bytes()
    nz_pilot_dataset.load()

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated serialization failure")

    monkeypatch.setattr(
        "policyengine.tax_benefit_models.nz.datasets._put_nz_hdf_table",
        boom,
    )
    with pytest.raises(RuntimeError, match="simulated serialization failure"):
        nz_pilot_dataset.save()

    # Existing destination file must remain byte-for-byte intact, with no stray temp files.
    assert path.read_bytes() == before_bytes
    assert list(tmp_path.glob("*.tmp")) == []


def test_hdf5_and_json_round_trip_preserve_output_marker_metadata_and_distinct_periods(
    tmp_path, nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    before = sha256(input_path.read_bytes()).hexdigest()
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2025,
    )
    output = simulation.output_dataset
    assert output.year == 2026
    assert output.policy_period == 2025
    assert output.is_output_dataset is True

    # JSON round-trip on the populated output dataset AND enclosing Simulation.
    dumped_dataset = output.model_dump_json()
    restored_dataset = MicrocosmNewZealandDataset.model_validate_json(dumped_dataset)
    assert restored_dataset.year == 2026
    assert restored_dataset.policy_period == 2025
    assert restored_dataset.is_output_dataset is True
    assert restored_dataset.metadata == output.metadata
    np.testing.assert_allclose(
        restored_dataset.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].to_numpy(),
        output.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].to_numpy(),
    )
    assert isinstance(restored_dataset.data.person["sex"].dtype, pd.CategoricalDtype)
    assert isinstance(
        restored_dataset.data.person["nullable_flag"].dtype, pd.BooleanDtype
    )
    assert pd.isna(restored_dataset.data.person["nullable_flag"].iloc[1])

    sim_payload = json.loads(
        simulation.model_dump_json(include={"dataset", "output_dataset"})
    )
    assert sim_payload["output_dataset"]["policy_period"] == 2025
    assert sim_payload["output_dataset"]["is_output_dataset"] is True
    assert sim_payload["output_dataset"]["metadata"] == output.metadata
    assert "person" in sim_payload["output_dataset"]["data"]

    # HDF5 round-trip preserves distinct dataset/policy years, metadata,
    # categorical/nullable dtypes, and is_output_dataset=True.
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
    assert isinstance(reloaded.data.person["sex"].dtype, pd.CategoricalDtype)
    assert isinstance(reloaded.data.person["nullable_flag"].dtype, pd.BooleanDtype)
    assert pd.isna(reloaded.data.person["nullable_flag"].iloc[1])
    assert sha256(input_path.read_bytes()).hexdigest() == before


def test_ensure_does_not_return_stale_cache_across_periods_or_drift(
    monkeypatch, nz_pilot_dataset, stub_source_runtime
):
    v2026 = AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=2026)
    sim = Simulation(
        id="shared-nz-ensure-id",
        dataset=nz_pilot_dataset,
        tax_benefit_model_version=v2026,
    )
    sim.ensure()
    assert sim.output_dataset.policy_period == 2026
    levy_2026 = float(
        sim.output_dataset.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].iloc[-1]
    )
    assert levy_2026 == pytest.approx(1750.0)

    # Reusing the same simulation id with a different policy period must recompute.
    v2025 = AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=2025)
    sim_2025 = Simulation(
        id="shared-nz-ensure-id",
        dataset=nz_pilot_dataset,
        tax_benefit_model_version=v2025,
    )
    sim_2025.ensure()
    assert sim_2025.output_dataset.policy_period == 2025
    levy_2025 = float(
        sim_2025.output_dataset.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].iloc[-1]
    )
    assert levy_2025 == pytest.approx(1670.0)

    # Provenance drift must fail closed even on ensure() when the id is cached.
    changed = _make_test_provenance(v2025.modules)
    changed["rulespec"]["new_zealand_tree_sha256"] = "e" * 64
    monkeypatch.setattr(
        nz_model_module,
        "_build_runtime_provenance",
        lambda _root, _modules: changed,
    )
    sim_drifted = Simulation(
        id="shared-nz-ensure-id",
        dataset=nz_pilot_dataset,
        tax_benefit_model_version=v2025,
    )
    with pytest.raises(RuntimeError, match="changed after"):
        sim_drifted.ensure()


def test_run_rejects_unsupported_simulation_controls_and_output_dataset_reuse(
    nz_pilot_dataset, stub_source_runtime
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

    # Reusing a derived output dataset as input must be refused so outputs
    # from different policy periods can never be silently mixed.
    first_output = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2026,
    ).output_dataset
    with pytest.raises(ValueError, match="derived output dataset"):
        _run(first_output, rulespec_root=stub_source_runtime, period=2025)


def test_dataset_validation_enforces_frame_invariants_and_strict_hdf5_period(
    tmp_path, nz_pilot_dataset
):
    # Mislabeled period.
    mislabeled = MicrocosmNewZealandDataset(
        name=nz_pilot_dataset.name,
        description=nz_pilot_dataset.description,
        filepath=nz_pilot_dataset.filepath,
        year=2025,
    )
    with pytest.raises(ValueError, match="period mismatch"):
        mislabeled.load()

    # Missing, fractional, and multi-row _time_period HDF5 files must fail closed.
    for label, period_series in (
        ("missing", None),
        ("fractional", pd.Series([2026.9])),
        ("multirow", pd.Series([2026, 2027])),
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
            if period_series is not None:
                store.put("_time_period", period_series, format="table")
        ds = MicrocosmNewZealandDataset(
            name=f"bad-{label}",
            description="invalid _time_period",
            filepath=str(bad_h5),
            year=2026,
        )
        with pytest.raises(ValueError, match="_time_period"):
            ds.load()

    # Empty family even with explicit family_household_id must fail closed.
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

    # Empty household must fail closed.
    empty_hh = MicrocosmNewZealandDataset(
        name="empty-household",
        description="empty household row",
        filepath=str(tmp_path / "empty_hh.h5"),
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
                pd.DataFrame({"household_id": [1, 2], "household_weight": [2.0, 5.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="empty household_id"):
        empty_hh.save()

    # Unsorted group IDs must fail closed.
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

    # All-zero household weights must fail closed.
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

    # Cross-household family link mismatch must fail closed.
    bad_ds = MicrocosmNewZealandDataset(
        name="bad-cross-hh",
        description="person points to family in another household",
        filepath=str(tmp_path / "bad.h5"),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [20, 10],
                    }
                )
            ),
            family=MicroDataFrame(
                pd.DataFrame({"family_id": [10, 20], "family_household_id": [1, 2]})
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [1.0, 2.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="same household"):
        bad_ds.save()

    # Family spanning two households without family_household_id must fail closed.
    split_fam = MicrocosmNewZealandDataset(
        name="split-family",
        description="family members in two different households",
        filepath=str(tmp_path / "split_fam.h5"),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [10, 10],
                    }
                )
            ),
            family=MicroDataFrame(pd.DataFrame({"family_id": [10]})),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [2.0, 2.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="nest in exactly one household"):
        split_fam.save()

    # Canonical microcosm-frame NZ layout without family_household_id succeeds.
    no_fhh_path = tmp_path / "no_fhh.h5"
    MicrocosmNewZealandDataset(
        name="no-fhh",
        description="family table without explicit family_household_id",
        filepath=str(no_fhh_path),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [10, 20],
                    }
                )
            ),
            family=MicroDataFrame(pd.DataFrame({"family_id": [10, 20]})),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [3.0, 7.0]}),
                weights="household_weight",
            ),
        ),
    ).save()
    reloaded_no_fhh = MicrocosmNewZealandDataset(
        name="no-fhh",
        description="reload without family_household_id",
        filepath=str(no_fhh_path),
        year=2026,
    )
    reloaded_no_fhh.load()
    np.testing.assert_array_equal(
        reloaded_no_fhh.data.family["family_weight"], [3.0, 7.0]
    )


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
    # RuleSpec tree digest binds paths and bytes.
    first = tmp_path / "nz" / "a.yaml"
    second = tmp_path / "nz" / "nested" / "b.yml"
    second.parent.mkdir(parents=True)
    first.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    second.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    initial = nz_model_module._rulespec_tree_sha256(tmp_path)
    second.write_text("format: rulespec/v1\nrules: [changed]\n", encoding="utf-8")
    assert nz_model_module._rulespec_tree_sha256(tmp_path) != initial

    # Native extension layout 1: maturin package directory (__init__.py shim + .so binary).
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

    # Package directory with ONLY __init__.py and no binary must fail closed.
    so_file.unlink()
    with pytest.raises(ImportError, match="no compiled extension binary"):
        nz_model_module._native_extension_sha256("axiom_rules_engine_dense")

    # Native extension layout 2: direct single-file .so extension module.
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
    nz = nz_model_module
    import policyengine.core.simulation as simulation_module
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
    assert nz is not None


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


def test_saved_dataset_matches_the_current_axiom_hdf5_layout(nz_pilot_dataset):
    pytest.importorskip(
        "microcosm.frame",
        reason="microcosm-frame is an unpublished source dependency",
    )
    from microcosm.frame.adapters.axiom import AxiomEntityTableDataset

    current = AxiomEntityTableDataset(file_path=nz_pilot_dataset.filepath)
    assert current.time_period == 2026
    assert set(current.tables) == {"person", "family", "household"}
    assert "person_weight" not in current.tables["person"]
    assert "family_weight" not in current.tables["family"]
    assert current.tables["household"]["household_weight"].tolist() == HOUSEHOLD_WEIGHTS

    nz_pilot_dataset.load()
    np.testing.assert_array_equal(
        nz_pilot_dataset.data.family["family_weight"], FAMILY_WEIGHTS
    )
    np.testing.assert_array_equal(
        nz_pilot_dataset.data.person["person_weight"], PERSON_WEIGHTS
    )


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

    # Exact TY2026-27 (period=2026 -> 2026-04-01..2027-03-31) Schedule 1 bands:
    # $0 -> $0; $15,600 -> $1,638; $53,500 -> $8,270.50; $100,000 -> $22,877.50
    np.testing.assert_allclose(tax, [0.0, 1638.0, 8270.5, 22877.5], atol=1e-6)
    # Exact TY2026-27 ACC earners' levy incl. GST (1.75%):
    np.testing.assert_allclose(acc, [0.0, 273.0, 936.25, 1750.0], atol=1e-6)
