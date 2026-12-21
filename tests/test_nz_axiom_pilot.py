"""New Zealand Axiom pilot integration and source-stack contract tests.

Deterministic tests exercise the full PolicyEngine 3-entity dataset, weight
inheritance, explicit NZ tax-year period bounds, multi-module execution, and
content-derived provenance contract in ordinary CI using a strict runtime
double at the unpublished Microcosm/Axiom boundary. Set
``RUN_NZ_AXIOM_INTEGRATION=1`` to additionally execute the real source-only
stack against a checkout of ``TheAxiomFoundation/rulespec-nz``.
"""

import os
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.core import Simulation
from policyengine.tax_benefit_models.nz import (
    ACC_EARNERS_LEVY_EXCLUDING_GST,
    ACC_EARNERS_LEVY_INCLUDING_GST,
    DEFAULT_NZ_MODULES,
    INCOME_TAX_BEFORE_CREDITS,
    NZ_MODULE_BINDINGS,
    AxiomNewZealandPilot,
    MicrocosmNewZealandDataset,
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
        if mod_posix.endswith("individual_income_tax.yaml"):
            ti = frame.tables["person"]["taxable_income"].to_numpy(dtype=float)
            return {INCOME_TAX_BEFORE_CREDITS: ti * 0.2}
        if mod_posix.endswith("earners_levy.yaml"):
            earn = frame.tables["person"]["acc_earnings_for_earners_levy"].to_numpy(
                dtype=float
            )
            return {
                ACC_EARNERS_LEVY_INCLUDING_GST: earn * 0.0175,
                ACC_EARNERS_LEVY_EXCLUDING_GST: earn * 0.015217,
            }
        if mod_posix.endswith("family_scheme/tax_credits.yaml"):
            n_fam = len(frame.tables["family"])
            full = {
                "family_tax_credit_after_abatement": np.full(n_fam, 5000.0),
                "in_work_or_child_tax_credit_after_abatement": np.full(n_fam, 3000.0),
                "minimum_family_tax_credit": np.zeros(n_fam),
                "best_start_tax_credit": np.zeros(n_fam),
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
    person = MicroDataFrame(
        pd.DataFrame(
            {
                "person_id": [1, 2, 3, 4],
                "person_household_id": [1, 1, 2, 2],
                "person_family_id": [10, 10, 20, 20],
                "age": [35, 2, 40, 38],
                "taxable_income": INCOMES,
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
        year=2027,
        metadata=deepcopy(SOURCE_METADATA),
        data=NZYearData(person=person, family=family, household=household),
    ).save()
    return MicrocosmNewZealandDataset(
        name="microcosm-nz-test",
        description="four-person two-family nonuniform-weight NZ fixture",
        filepath=str(path),
        year=2027,
    )


def _run(
    dataset,
    *,
    rulespec_root,
    period=2027,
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


def test_nz_tax_year_bounds():
    assert nz_tax_year_bounds(2027) == ("2026-04-01", "2027-03-31", "tax_year")
    assert nz_tax_year_bounds(2026) == ("2025-04-01", "2026-03-31", "tax_year")
    with pytest.raises(ValueError, match="integer"):
        nz_tax_year_bounds(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="range"):
        nz_tax_year_bounds(1800)


def test_run_preserves_input_periods_3entity_weights_and_metadata(
    nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    before = sha256(input_path.read_bytes()).hexdigest()

    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2027,
        modules=["income_tax_schedule_1", "acc_earners_levy", "family_tax_credits"],
        output_variables={"family_tax_credits": ["family_tax_credit_after_abatement"]},
    )
    output = simulation.output_dataset

    assert sha256(input_path.read_bytes()).hexdigest() == before
    assert output.filepath is None
    assert output.year == 2027
    assert output.policy_period == 2027
    assert len(FakeAxiomEngine.instances) == 3
    for eng in FakeAxiomEngine.instances:
        assert eng.schema == "current-microcosm-nz-schema"
        assert eng.nesting == {"family": "household"}
        assert eng.rulespec_roots == (stub_source_runtime.resolve(),)
        assert eng.periods == {
            2027: FakeAxiomPeriod(start="2026-04-01", end="2027-03-31", kind="tax_year")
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

    run_metadata = output.metadata["policyengine_axiom_runs"][-1]
    assert run_metadata["tax_year_bounds"] == {
        "start": "2026-04-01",
        "end": "2027-03-31",
        "kind": "tax_year",
    }
    assert run_metadata["configuration"]["modules"] == [
        "income_tax_schedule_1",
        "acc_earners_levy",
        "family_tax_credits",
    ]
    assert nz_pilot_dataset.metadata == SOURCE_METADATA

    simulation.save()
    with pytest.raises(ValueError, match="without a filepath"):
        output.save()
    assert sha256(input_path.read_bytes()).hexdigest() == before


def test_default_policy_period_and_modules(nz_pilot_dataset, stub_source_runtime):
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=None,
    )
    assert simulation.tax_benefit_model_version.modules == list(DEFAULT_NZ_MODULES)
    assert simulation.output_dataset.policy_period == 2027
    assert len(FakeAxiomEngine.instances) == len(DEFAULT_NZ_MODULES)


def test_output_metadata_round_trips_on_distinct_hdf5_path(
    tmp_path, nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    before = sha256(input_path.read_bytes()).hexdigest()
    output = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2027,
    ).output_dataset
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

    assert reloaded.policy_period == 2027
    assert reloaded.metadata == output.metadata
    assert sha256(input_path.read_bytes()).hexdigest() == before


def test_dataset_rejects_mislabeled_period_and_invalid_entity_links(
    tmp_path, nz_pilot_dataset
):
    mislabeled = MicrocosmNewZealandDataset(
        name=nz_pilot_dataset.name,
        description=nz_pilot_dataset.description,
        filepath=nz_pilot_dataset.filepath,
        year=2026,
    )
    with pytest.raises(ValueError, match="period mismatch"):
        mislabeled.load()

    # Cross-household family link mismatch must fail closed.
    bad_ds = MicrocosmNewZealandDataset(
        name="bad-cross-hh",
        description="person points to family in another household",
        filepath=str(tmp_path / "bad.h5"),
        year=2027,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_family_id": [20],
                    }
                )
            ),
            family=MicroDataFrame(
                pd.DataFrame({"family_id": [20], "family_household_id": [2]})
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [1.0, 2.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="same household"):
        bad_ds.save()

    # Mismatched redundant legacy family_weight must fail closed.
    bad_wt = MicrocosmNewZealandDataset(
        name="bad-family-weight",
        description="mismatched family_weight",
        filepath=str(tmp_path / "bad_wt.h5"),
        year=2027,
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
                pd.DataFrame(
                    {
                        "family_id": [10],
                        "family_household_id": [1],
                        "family_weight": [999.0],
                    }
                ),
                weights="family_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1], "household_weight": [3.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="family.family_weight values do not"):
        bad_wt.save()

    # Family spanning two households without family_household_id must fail closed.
    split_fam = MicrocosmNewZealandDataset(
        name="split-family",
        description="family members in two different households",
        filepath=str(tmp_path / "split_fam.h5"),
        year=2027,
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

    # Canonical microcosm-frame NZ layout without family_household_id succeeds
    # and derives family_weight from person memberships.
    no_fhh_path = tmp_path / "no_fhh.h5"
    MicrocosmNewZealandDataset(
        name="no-fhh",
        description="family table without explicit family_household_id",
        filepath=str(no_fhh_path),
        year=2027,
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
        year=2027,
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
        period=2027,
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


def test_rulespec_tree_and_package_digests(monkeypatch, tmp_path):
    first = tmp_path / "nz" / "a.yaml"
    second = tmp_path / "nz" / "nested" / "b.yml"
    second.parent.mkdir(parents=True)
    first.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    second.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    initial = nz_model_module._rulespec_tree_sha256(tmp_path)
    second.write_text("format: rulespec/v1\nrules: [changed]\n", encoding="utf-8")
    assert nz_model_module._rulespec_tree_sha256(tmp_path) != initial

    pkg = tmp_path / "microcosm" / "frame"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(
        nz_model_module,
        "find_spec",
        lambda _name: SimpleNamespace(submodule_search_locations=[str(pkg)]),
    )
    pkg_initial = nz_model_module._package_tree_sha256("microcosm.frame")
    (pkg / "__init__.py").write_text("x = 2\n", encoding="utf-8")
    assert nz_model_module._package_tree_sha256("microcosm.frame") != pkg_initial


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
    assert current.time_period == 2027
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
def test_real_source_stack_computes_nz_income_tax_and_acc(nz_pilot_dataset):
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=RULESPEC_ROOT,
        period=2027,
        modules=["income_tax_schedule_1", "acc_earners_levy"],
    )
    person = pd.DataFrame(simulation.output_dataset.data.person)
    tax = person[INCOME_TAX_BEFORE_CREDITS].to_numpy()
    acc = person[ACC_EARNERS_LEVY_INCLUDING_GST].to_numpy()

    # Exact TY2026-27 statutory Schedule 1 bands:
    # $0 -> $0; $15,600 -> $1,638; $53,500 -> $8,270.50; $100,000 -> $22,877.50
    np.testing.assert_allclose(tax, [0.0, 1638.0, 8270.5, 22877.5], atol=1e-6)
    # Exact TY2026-27 ACC earners' levy incl. GST (1.75%):
    np.testing.assert_allclose(acc, [0.0, 273.0, 936.25, 1750.0], atol=1e-6)
