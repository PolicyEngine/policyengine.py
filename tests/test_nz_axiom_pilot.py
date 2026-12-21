"""New Zealand Axiom pilot integration and source-stack contract tests.

Deterministic tests exercise the full PolicyEngine 3-entity dataset, weight
resolution through Frame, explicit NZ tax-year period bounds (tax-year start
year = 2026 for TY2026-27: 2026-04-01..2027-03-31), atomic collision-free HDF5
persistence (including literal "nan" strings, categoricals, exact Decimals,
nullable booleans, timestamps, and full PyTables-tree unmanaged-content
protection), full Simulation JSON round-tripping with nested include/exclude
filters without regressing other countries, cache isolation, load-time input
and native-binary provenance hashing, and control rejection. Set
``RUN_NZ_AXIOM_INTEGRATION=1`` to additionally execute the real source-only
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
from policyengine.tax_benefit_models.be import BEYearData, MicrocosmBelgiumDataset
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
    """Fixture with closed Microcosm-NZ columns plus categorical/nullable/decimal/timestamp dtypes."""
    person = MicroDataFrame(
        pd.DataFrame(
            {
                "person_id": [1, 2, 3, 4],
                "person_household_id": [1, 1, 2, 2],
                "person_family_id": [10, 10, 20, 20],
                "age": [35, 2, 40, 38],
                "birth_date": pd.to_datetime(
                    ["1991-04-01", "2024-06-15", "1986-01-10", "1988-09-20"]
                ),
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


def test_run_records_load_time_source_digest_handles_timestamps_and_rejects_output_collision(
    tmp_path, nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    original_sha = sha256(input_path.read_bytes()).hexdigest()

    # Load first, then replace the underlying file on disk: run() MUST report
    # the load-time source_file_sha256, never the replacement file's digest.
    nz_pilot_dataset.load()
    assert nz_pilot_dataset.source_file_sha256 == original_sha
    replacement_bytes = b"replaced-after-load"
    input_path.write_bytes(replacement_bytes)
    assert sha256(replacement_bytes).hexdigest() != original_sha

    sim = _run(nz_pilot_dataset, rulespec_root=stub_source_runtime, period=2026)
    assert FakeFrame.latest.resolved_entities == ["family", "person"]
    inputs_prov = sim.output_dataset.metadata["policyengine_axiom_runs"][-1]["inputs"]
    assert inputs_prov["source_file_sha256"] == original_sha
    assert len(inputs_prov["input_tables_sha256"]) == 64

    # Changing in-memory earnings changes input_tables_sha256.
    nz_pilot_dataset.data.person["acc_earnings_for_earners_levy"] = [
        0.0,
        20_000.0,
        60_000.0,
        150_000.0,
    ]
    sim2 = _run(nz_pilot_dataset, rulespec_root=stub_source_runtime, period=2026)
    assert (
        sim2.output_dataset.metadata["policyengine_axiom_runs"][-1]["inputs"][
            "input_tables_sha256"
        ]
        != inputs_prov["input_tables_sha256"]
    )

    # Generated person-level ACC output colliding with an existing family-level
    # column must be rejected rather than producing an unsavable output dataset.
    nz_pilot_dataset.data.family[ACC_EARNERS_LEVY_INCLUDING_GST] = [0.0, 0.0]
    with pytest.raises(ValueError, match="collides with existing column"):
        _run(nz_pilot_dataset, rulespec_root=stub_source_runtime, period=2026)


def test_hdf5_unmanaged_tree_protection_fixed_period_and_categorical_validation(
    tmp_path, nz_pilot_dataset
):
    # Native PyTables /calibration node, leaf block0_values.attrs.build_id, and
    # root attrs.info must ALL be detected and block save() without destroying them.
    base_bytes = Path(nz_pilot_dataset.filepath).read_bytes()

    for label, mutate in (
        (
            "native_node",
            lambda st: st._handle.create_array("/", "calibration", [1, 2, 3]),
        ),
        (
            "leaf_attr",
            lambda st: setattr(
                st._handle.get_node("/person/block0_values")._v_attrs,
                "build_id",
                "custom-leaf-attr",
            ),
        ),
        (
            "root_attr",
            lambda st: setattr(st._handle.root._v_attrs, "info", "custom-root-attr"),
        ),
    ):
        p = tmp_path / f"unmanaged_{label}.h5"
        p.write_bytes(base_bytes)
        with pd.HDFStore(p, mode="a") as store:
            mutate(store)
        before = p.read_bytes()
        ds = MicrocosmNewZealandDataset(
            name=f"unmanaged-{label}",
            description=label,
            filepath=str(p),
            year=2026,
        )
        ds.load()
        with pytest.raises(ValueError, match="unmanaged tables or attributes"):
            ds.save()
        assert p.read_bytes() == before

    # Valid fixed-format integer _time_period Series MUST load and save cleanly.
    fixed_period_path = tmp_path / "fixed_period.h5"
    with pd.HDFStore(fixed_period_path, mode="w") as store:
        store.put(
            "person",
            pd.DataFrame(
                {"person_id": [1], "person_household_id": [1], "person_family_id": [10]}
            ),
            format="fixed",
        )
        store.put("family", pd.DataFrame({"family_id": [10]}), format="fixed")
        store.put(
            "household",
            pd.DataFrame({"household_id": [1], "household_weight": [2.0]}),
            format="fixed",
        )
        store.put(
            "_time_period",
            pd.Series([2026], dtype="int64", name="year"),
            format="fixed",
        )
    fixed_ds = MicrocosmNewZealandDataset(
        name="fixed-period",
        description="fixed format period series",
        filepath=str(fixed_period_path),
        year=2026,
    )
    fixed_ds.load()
    fixed_ds.save()  # must NOT be falsely rejected as unmanaged

    # Tuple-valued categories must be rejected before writing HDF5.
    bad_cat_path = tmp_path / "tuple_cat.h5"
    bad_cat = MicrocosmNewZealandDataset(
        name="tuple-cat",
        description="tuple categories",
        filepath=str(bad_cat_path),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_family_id": [10],
                        "bad_cat": pd.Categorical([("a", 1)]),
                        "person_weight": [1.0],
                    }
                ),
                weights="person_weight",
            ),
            family=MicroDataFrame(
                pd.DataFrame({"family_id": [10], "family_weight": [1.0]}),
                weights="family_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1], "household_weight": [1.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="unsupported category"):
        bad_cat.save()
    assert not bad_cat_path.exists()

    # Stale categorical metadata omitting an actual value must fail closed on load.
    stale_cat_path = tmp_path / "stale_cat.h5"
    stale_cat_path.write_bytes(base_bytes)
    with pd.HDFStore(stale_cat_path, mode="a") as store:
        store.get_storer(
            "person"
        ).attrs._policyengine_nz_categorical_codec = json.dumps(
            {"sex": {"categories": ["female"], "ordered": False}}
        )
    with pytest.raises(ValueError, match="absent from declared categories"):
        MicrocosmNewZealandDataset(
            name="stale-cat",
            description="stale categories",
            filepath=str(stale_cat_path),
            year=2026,
        ).load()


def test_scoped_serialization_nested_filters_drift_on_restore_and_cross_country_safety(
    monkeypatch, nz_pilot_dataset, stub_source_runtime
):
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2025,
    )

    # Nested filters inside dataset.data.person MUST filter out excluded records.
    cols_only = json.loads(
        simulation.model_dump_json(
            include={"dataset": {"data": {"person": {"columns"}}}}
        )
    )
    assert set(cols_only["dataset"]["data"]["person"]) == {"columns"}
    assert "data" not in cols_only["dataset"]["data"]["person"]
    assert "index" not in cols_only["dataset"]["data"]["person"]

    excl_person_data = json.loads(
        simulation.model_dump_json(
            exclude={
                "dataset": {"data": {"person": {"data"}}},
                "output_dataset": {"data": {"person": {"data"}}},
            }
        )
    )
    assert "data" not in excl_person_data["dataset"]["data"]["person"]
    assert "data" not in excl_person_data["output_dataset"]["data"]["person"]

    # Full Simulation JSON round-trip preserves pinned runtime provenance/version/id,
    # so simulated runtime drift MUST still fail closed on the restored Simulation!
    dumped = simulation.model_dump_json()
    changed = _make_test_provenance(simulation.tax_benefit_model_version.modules)
    changed["rulespec"]["new_zealand_tree_sha256"] = "d" * 64
    monkeypatch.setattr(
        nz_model_module,
        "_build_runtime_provenance",
        lambda _root, _modules: changed,
    )
    restored = Simulation.model_validate_json(dumped)
    assert isinstance(restored.dataset, MicrocosmNewZealandDataset)
    assert isinstance(restored.output_dataset, MicrocosmNewZealandDataset)
    assert isinstance(restored.tax_benefit_model_version, AxiomNewZealandPilot)
    assert (
        restored.tax_benefit_model_version.version
        == simulation.tax_benefit_model_version.version
    )
    assert restored.dataset.source_file_sha256 == simulation.dataset.source_file_sha256
    with pytest.raises(RuntimeError, match="changed after"):
        restored.run()

    # Cross-country regression: populated Belgian Simulation MUST still serialize
    # cleanly without PydanticSerializationError (no global SerializeAsAny).
    be_ds = MicrocosmBelgiumDataset(
        name="be-test",
        description="be regression",
        year=2026,
        data=BEYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_weight": [1.0],
                    }
                ),
                weights="person_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1], "household_weight": [1.0]}),
                weights="household_weight",
            ),
        ),
    )
    be_sim = Simulation(dataset=be_ds)
    be_payload = json.loads(be_sim.model_dump_json(include={"dataset"}))
    assert be_payload["dataset"]["year"] == 2026


def test_json_round_trip_preserves_ordered_categorical_index_multiindex_and_strict_bools():
    # Ordered CategoricalIndex ["z", "a"] must preserve ordering for map_to_entity.
    cat_idx = pd.CategoricalIndex(
        ["z", "a"], categories=["z", "a"], ordered=True, name="tier"
    )
    fam_df = pd.DataFrame(
        {"family_id": [10, 20], "family_weight": [2.0, 5.0]},
        index=cat_idx,
    )
    yr = NZYearData(
        person=MicroDataFrame(
            pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "age": [37, 78],
                    "flag": [True, False],
                    "person_weight": [2.0, 5.0],
                }
            ),
            weights="person_weight",
        ),
        family=MicroDataFrame(fam_df, weights="family_weight"),
        household=MicroDataFrame(
            pd.DataFrame(
                {"household_id": [1, 2], "household_weight": [2.0, 5.0]},
                index=pd.MultiIndex.from_tuples(
                    [("r1", 1), ("r2", 2)], names=["region", "slot"]
                ),
            ),
            weights="household_weight",
        ),
    )
    before_mapped = yr.map_to_entity("person", "family", columns=["age"])[
        "age"
    ].tolist()
    restored = NZYearData.model_validate_json(yr.model_dump_json())
    assert isinstance(restored.family.index, pd.CategoricalIndex)
    assert restored.family.index.ordered is True
    assert restored.family.index.categories.tolist() == ["z", "a"]
    assert isinstance(restored.household.index, pd.MultiIndex)
    assert list(restored.household.index.names) == ["region", "slot"]
    after_mapped = restored.map_to_entity("person", "family", columns=["age"])[
        "age"
    ].tolist()
    assert after_mapped == before_mapped

    # Ordinary bool dtype in JSON MUST reject string "False" instead of truthy coercion.
    payload = json.loads(yr.model_dump_json())
    payload["person"]["data"]["flag"] = ["False", "True"]
    with pytest.raises(ValueError, match="non-boolean value"):
        NZYearData.model_validate(payload)


def test_structural_column_ownership_and_cache_isolation(
    tmp_path, nz_pilot_dataset, stub_source_runtime
):
    # Structural columns on the wrong entity (person.family_id, person.household_weight)
    # must fail closed.
    for bad_col in ("family_id", "household_weight"):
        bad = MicrocosmNewZealandDataset(
            name=f"bad-{bad_col}",
            description="misplaced structural column",
            filepath=str(tmp_path / f"bad_{bad_col}.h5"),
            year=2026,
            data=NZYearData(
                person=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "person_id": [1],
                            "person_household_id": [1],
                            "person_family_id": [10],
                            bad_col: [1],
                        }
                    )
                ),
                family=MicroDataFrame(pd.DataFrame({"family_id": [10]})),
                household=MicroDataFrame(
                    pd.DataFrame({"household_id": [1], "household_weight": [1.0]}),
                    weights="household_weight",
                ),
            ),
        )
        with pytest.raises(ValueError, match="belongs on entity"):
            bad.save()

    # Cache isolation: NZ ensure() does not populate shared Simulation._cache.
    shared_id = "shared-nz-cross-country-id"
    simulation_module._cache.clear()
    v2026 = AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), period=2026)
    sim = Simulation(
        id=shared_id,
        dataset=nz_pilot_dataset,
        tax_benefit_model_version=v2026,
    )
    sim.ensure()
    assert simulation_module._cache.get(shared_id) is None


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

    first_output = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2026,
    ).output_dataset
    saved_output_path = tmp_path / "persisted_output.h5"
    first_output.filepath = str(saved_output_path)
    first_output.save()
    lazy_reopened = MicrocosmNewZealandDataset(
        name="persisted-output",
        description="reopened saved output",
        filepath=str(saved_output_path),
        year=2026,
    )
    with pytest.raises(ValueError, match="derived output dataset"):
        _run(lazy_reopened, rulespec_root=stub_source_runtime, period=2025)


def test_rulespec_tree_and_native_extension_digests(monkeypatch, tmp_path):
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
    assert (
        nz_model_module._native_extension_sha256("axiom_rules_engine_dense")
        != digest_v1
    )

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
    assert (
        nz_model_module._native_extension_sha256("axiom_rules_engine_dense")
        != direct_v1
    )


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


def test_microcosm_frame_interop_preserves_exact_decimals_and_weights(
    tmp_path, nz_pilot_dataset
):
    pytest.importorskip(
        "microcosm.frame",
        reason="microcosm-frame is an unpublished source dependency",
    )
    from microcosm.frame.adapters.axiom import AxiomEntityTableDataset

    # Both our loader AND Microcosm's AxiomEntityTableDataset MUST receive exact
    # Decimal instances (not strings) and zero /meta sub-keys.
    current = AxiomEntityTableDataset(file_path=nz_pilot_dataset.filepath)
    assert current.time_period == 2026
    assert set(current.tables) == {"person", "family", "household"}
    decimals = current.tables["family"]["family_income_exact"].tolist()
    assert decimals == [Decimal("50000.00"), Decimal("12345.67")]
    assert all(isinstance(v, Decimal) for v in decimals)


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
