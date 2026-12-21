"""New Zealand Axiom pilot integration and source-stack contract tests.

Deterministic tests exercise the full PolicyEngine 3-entity dataset, weight
resolution through Frame, explicit NZ tax-year period bounds (tax-year start
year = 2026 for TY2026-27: 2026-04-01..2027-03-31), atomic collision-free HDF5
persistence (including literal "nan" strings, categoricals, exact Decimals,
nullable booleans, timestamps, and full PyTables-tree unmanaged-content
protection), full Simulation JSON round-tripping with wildcard/frozenset
include/exclude filters without regressing UK or Belgium, cache isolation,
load-time input and native-binary provenance hashing, and control rejection.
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

from policyengine.core import (
    Dataset,
    Dynamic,
    Policy,
    RowFilterStrategy,
    Simulation,
    TaxBenefitModel,
    TaxBenefitModelVersion,
)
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
from policyengine.tax_benefit_models.nz import datasets as nz_datasets_module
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
    override_resolved_weights = None

    def __init__(self, tables, schema, weights):
        self.tables = {name: table.copy() for name, table in tables.items()}
        self.schema = schema
        self.weights = weights
        self.resolved_entities = []
        type(self).latest = self

    def resolve_weights(self, entity):
        self.resolved_entities.append(entity)
        if (
            type(self).override_resolved_weights is not None
            and entity in type(self).override_resolved_weights
        ):
            return FakeWeights(
                values=type(self).override_resolved_weights[entity],
                kind=self.weights["household"].kind,
            )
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
    FakeFrame.override_resolved_weights = None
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


def test_run_multi_module_weighted_results_input_provenance_and_frame_weight_guard(
    nz_pilot_dataset, stub_source_runtime
):
    input_path = Path(nz_pilot_dataset.filepath)
    original_sha = sha256(input_path.read_bytes()).hexdigest()

    # Load first, then replace file on disk: run() MUST keep load-time digest.
    nz_pilot_dataset.load()
    assert nz_pilot_dataset.source_file_sha256 == original_sha
    input_path.write_bytes(b"replaced-after-load")

    nz_pilot_dataset.data.person["taxable_income"] = INCOMES
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2026,
        modules=["acc_earners_levy", "income_tax_schedule_1", "family_tax_credits"],
        output_variables={"family_tax_credits": ["family_tax_credit_after_abatement"]},
    )
    output = simulation.output_dataset
    assert output.year == 2026
    assert output.policy_period == 2026
    assert output.is_output_dataset is True
    assert FakeFrame.latest.resolved_entities == ["family", "person"]
    assert float(output.data.person[INCOME_TAX_BEFORE_CREDITS].sum()) == pytest.approx(
        159_740.0
    )
    assert float(
        output.data.family["family_tax_credit_after_abatement"].sum()
    ) == pytest.approx(35_000.0)
    inputs_prov = output.metadata["policyengine_axiom_runs"][-1]["inputs"]
    assert inputs_prov["source_file_sha256"] == original_sha
    assert len(inputs_prov["input_tables_sha256"]) == 64

    # Non-finite values (+inf, -inf, NaN) MUST produce distinct input digests.
    digests = []
    for special in (float("inf"), float("-inf"), float("nan")):
        nz_pilot_dataset.data.person["extra_metric"] = [special, 1.0, 2.0, 3.0]
        sim_special = _run(
            nz_pilot_dataset, rulespec_root=stub_source_runtime, period=2026
        )
        digests.append(
            sim_special.output_dataset.metadata["policyengine_axiom_runs"][-1][
                "inputs"
            ]["input_tables_sha256"]
        )
    assert len(set(digests)) == 3
    nz_pilot_dataset.data.person = MicroDataFrame(
        pd.DataFrame(nz_pilot_dataset.data.person).drop(columns=["extra_metric"]),
        weights="person_weight",
    )

    # Disagreement between Frame.resolve_weights() and exact ID weight mapping
    # (e.g., mixed signed/unsigned >2**53 IDs) must fail closed.
    FakeFrame.override_resolved_weights = {"family": [2.0, 2.0]}
    with pytest.raises(ValueError, match="disagreed with exact household weight"):
        _run(nz_pilot_dataset, rulespec_root=stub_source_runtime, period=2026)
    FakeFrame.override_resolved_weights = None

    # Cross-entity generated output collision must fail closed.
    nz_pilot_dataset.data.family[ACC_EARNERS_LEVY_INCLUDING_GST] = [0.0, 0.0]
    with pytest.raises(ValueError, match="collides with existing column"):
        _run(nz_pilot_dataset, rulespec_root=stub_source_runtime, period=2026)


def test_hdf5_unmanaged_tree_atomic_save_concurrent_load_and_categoricals(
    monkeypatch, tmp_path, nz_pilot_dataset
):
    base_bytes = Path(nz_pilot_dataset.filepath).read_bytes()

    # Native top-level /calibration, descendant /person/calibration, fake
    # fixed-format children (/person/values, /person/index, /person/block999_values),
    # leaf block0_values.attrs.build_id, and root attrs.info must ALL block save().
    for label, mutate in (
        (
            "native_top_node",
            lambda st: st._handle.create_array("/", "calibration", [1, 2, 3]),
        ),
        (
            "native_descendant_node",
            lambda st: st._handle.create_array("/person", "calibration", [1, 2, 3]),
        ),
        (
            "fake_series_values_under_frame",
            lambda st: st._handle.create_array("/person", "values", [1, 2, 3]),
        ),
        (
            "fake_series_index_under_frame",
            lambda st: st._handle.create_array("/person", "index", [1, 2, 3]),
        ),
        (
            "fake_out_of_range_block",
            lambda st: st._handle.create_array("/person", "block999_values", [1, 2, 3]),
        ),
        (
            "native_array_at_meta",
            lambda st: st._handle.create_array("/person", "meta", [1, 2, 3]),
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

    # Atomic save: hashing failure BEFORE os.replace() leaves destination intact.
    target = tmp_path / "atomic_target.h5"
    target.write_bytes(base_bytes)
    ds_atomic = MicrocosmNewZealandDataset(
        name="atomic", description="atomic test", filepath=str(target), year=2026
    )
    ds_atomic.load()
    monkeypatch.setattr(
        nz_datasets_module,
        "_sha256_file",
        lambda _p: (_ for _ in ()).throw(OSError("simulated hash failure")),
    )
    with pytest.raises(OSError, match="simulated hash failure"):
        ds_atomic.save()
    assert target.read_bytes() == base_bytes
    assert list(tmp_path.glob("*.tmp")) == []
    monkeypatch.undo()

    # Load failure must NOT leave partial mutations on self (metadata/policy_period).
    bad_load_path = tmp_path / "bad_load_no_mutate.h5"
    with pd.HDFStore(bad_load_path, mode="w") as store:
        store.put(
            "person",
            pd.DataFrame(
                {
                    "person_id": [1],
                    "person_household_id": [1],
                    "person_family_id": [999],
                }
            ),
            format="fixed",
        )
        store.put("family", pd.DataFrame({"family_id": [10]}), format="fixed")
        store.put(
            "household",
            pd.DataFrame({"household_id": [1], "household_weight": [1.0]}),
            format="fixed",
        )
        store.put("_time_period", pd.Series([2026], dtype="int64"), format="table")
        store.get_storer("_time_period").attrs.policyengine_metadata_json = json.dumps(
            {"should_not_stick": True}
        )
        store.get_storer("_time_period").attrs.policyengine_policy_period = 2025
    unmutated = MicrocosmNewZealandDataset(
        name="no-mutate",
        description="failed load leaves state clean",
        filepath=str(bad_load_path),
        year=2026,
    )
    with pytest.raises(ValueError, match="person_family_id"):
        unmutated.load()
    assert unmutated.metadata == {}
    assert unmutated.policy_period is None
    assert unmutated.source_file_sha256 is None

    # Household MultiIndex repeated HDF5 save MUST succeed (axis1_nlevels + levels/labels).
    mi_path = tmp_path / "multiindex_hh.h5"
    mi_ds = MicrocosmNewZealandDataset(
        name="mi-hh",
        description="household MultiIndex repeated save",
        filepath=str(mi_path),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [10, 20],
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
                pd.DataFrame(
                    {"household_id": [1, 2], "household_weight": [2.0, 5.0]},
                    index=pd.MultiIndex.from_tuples(
                        [("north", 1), ("south", 2)], names=["island", "slot"]
                    ),
                ),
                weights="household_weight",
            ),
        ),
    )
    mi_ds.save()
    mi_ds.load()
    mi_ds.save()

    # Unrelated /household/axis1 alongside a MultiIndex, custom axis1_name_source
    # on a level, and a native /person array destination must ALL block save().
    for label, mutate in (
        (
            "mi_extra_axis1",
            lambda st: st._handle.create_array("/household", "axis1", [1, 2]),
        ),
        (
            "mi_extra_level_attr",
            lambda st: setattr(
                st._handle.get_node("/household/axis1_level0")._v_attrs,
                "axis1_name_source",
                "bad",
            ),
        ),
    ):
        bad_mi = tmp_path / f"{label}.h5"
        bad_mi.write_bytes(mi_path.read_bytes())
        with pd.HDFStore(bad_mi, mode="a") as st:
            mutate(st)
        before_bad_mi = bad_mi.read_bytes()
        ds_bad_mi = MicrocosmNewZealandDataset(
            name=label, description=label, filepath=str(bad_mi), year=2026
        )
        ds_bad_mi.load()
        with pytest.raises(ValueError, match="unmanaged tables or attributes"):
            ds_bad_mi.save()
        assert bad_mi.read_bytes() == before_bad_mi

    # Native /person array at existing destination must refuse overwrite.
    native_person_path = tmp_path / "native_person_array.h5"
    with pd.HDFStore(native_person_path, mode="w") as st:
        st._handle.create_array("/", "person", [1, 2, 3])
    before_native = native_person_path.read_bytes()
    mi_copy = MicrocosmNewZealandDataset(
        name="overwrite-native",
        description="refuse overwriting native /person array",
        filepath=str(native_person_path),
        year=2026,
        data=mi_ds.data,
    )
    with pytest.raises(ValueError, match="unmanaged tables or attributes"):
        mi_copy.save()
    assert native_person_path.read_bytes() == before_native

    # Leaf nan_rep attribute (pandas 3.1.2 fixed format) must NOT block save().
    p312_path = tmp_path / "pandas312_leaf_nan_rep.h5"
    p312_path.write_bytes(mi_path.read_bytes())
    with pd.HDFStore(p312_path, mode="a") as st:
        st._handle.get_node("/person/axis0")._v_attrs.nan_rep = "nan"
    ds_p312 = MicrocosmNewZealandDataset(
        name="p312",
        description="pandas 3.1.2 leaf nan_rep",
        filepath=str(p312_path),
        year=2026,
    )
    ds_p312.load()
    ds_p312.save()

    # Late NZYearData construction failure after loading metadata must leave self unmutated.
    mi_ds_before_meta = deepcopy(mi_ds.metadata)
    mi_ds_before_sha = mi_ds.source_file_sha256
    monkeypatch.setattr(
        nz_datasets_module,
        "NZYearData",
        lambda **_kw: (_ for _ in ()).throw(
            RecursionError("simulated late build error")
        ),
    )
    with pytest.raises(RecursionError, match="simulated late build error"):
        mi_ds.load()
    assert mi_ds.metadata == mi_ds_before_meta
    assert mi_ds.source_file_sha256 == mi_ds_before_sha
    monkeypatch.undo()

    # Injected _put_nz_hdf_table failure preserves existing HDF5 file byte-for-byte.
    before_mi = mi_path.read_bytes()
    monkeypatch.setattr(
        nz_datasets_module,
        "_put_nz_hdf_table",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("injected write error")),
    )
    with pytest.raises(RuntimeError, match="injected write error"):
        mi_ds.save()
    assert mi_path.read_bytes() == before_mi
    monkeypatch.undo()

    # np.datetime64 and np.timedelta64 inside object-index categories must be rejected.
    for temporal_label, temporal_val in (
        ("dt_cat", np.datetime64("2026-01-01", "ns")),
        ("td_cat", np.timedelta64(1, "ns")),
    ):
        dt_cat_path = tmp_path / f"{temporal_label}.h5"
        dt_cat_ds = MicrocosmNewZealandDataset(
            name=temporal_label,
            description=f"{temporal_label} category",
            filepath=str(dt_cat_path),
            year=2026,
            data=NZYearData(
                person=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "person_id": [1],
                            "person_household_id": [1],
                            "person_family_id": [10],
                            "t_cat": pd.Categorical.from_codes(
                                [0],
                                categories=pd.Index([temporal_val], dtype=object),
                            ),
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
        with pytest.raises(ValueError, match="unsupported temporal category"):
            dt_cat_ds.save()
        with pytest.raises(ValueError, match="unsupported temporal category"):
            dt_cat_ds.model_dump_json()
        assert not dt_cat_path.exists()

    # Fixed-format integer _time_period Series MUST load and save cleanly.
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
    fixed_ds.save()

    # Non-string (777) and empty-string ("") column labels must be rejected
    # consistently across BOTH HDF5 and JSON serialization.
    for bad_col_name in (777, ""):
        bad_label_path = tmp_path / f"bad_col_{repr(bad_col_name)}.h5"
        bad_label_ds = MicrocosmNewZealandDataset(
            name="bad-col",
            description="invalid column name",
            filepath=str(bad_label_path),
            year=2026,
            data=NZYearData(
                person=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "person_id": [1],
                            "person_household_id": [1],
                            "person_family_id": [10],
                            bad_col_name: pd.Categorical(["a"]),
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
        with pytest.raises(ValueError, match="non-empty strings"):
            bad_label_ds.save()
        with pytest.raises(ValueError, match="non-empty strings"):
            bad_label_ds.model_dump_json()
        assert not bad_label_path.exists()

    # Mixed >2**53 int + float categorical MUST preserve 9007199254740993 exactly
    # without rounding to float64 9007199254740992.0 in both HDF5 and JSON.
    big_int = 9007199254740993
    big_cat_path = tmp_path / "big_cat.h5"
    big_cat_ds = MicrocosmNewZealandDataset(
        name="big-cat",
        description="exact >2**53 int + float categorical",
        filepath=str(big_cat_path),
        year=2026,
        data=NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1, 2],
                        "person_household_id": [1, 2],
                        "person_family_id": [10, 20],
                        "mixed_cat": pd.Categorical.from_codes(
                            [0, 1],
                            categories=pd.Index([big_int, 0.1], dtype=object),
                        ),
                        "note": ["nan", "ok"],
                        "person_weight": [1.0, 2.0],
                    }
                ),
                weights="person_weight",
            ),
            family=MicroDataFrame(
                pd.DataFrame({"family_id": [10, 20], "family_weight": [1.0, 2.0]}),
                weights="family_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame({"household_id": [1, 2], "household_weight": [1.0, 2.0]}),
                weights="household_weight",
            ),
        ),
    )
    big_cat_ds.save()
    big_reloaded = MicrocosmNewZealandDataset(
        name="big-cat", description="reload", filepath=str(big_cat_path), year=2026
    )
    big_reloaded.load()
    assert big_reloaded.data.person["mixed_cat"].tolist() == [big_int, 0.1]
    assert type(big_reloaded.data.person["mixed_cat"].iloc[0]) is int
    assert big_reloaded.data.person["note"].tolist() == ["nan", "ok"]
    big_json = MicrocosmNewZealandDataset.model_validate_json(
        big_reloaded.model_dump_json()
    )
    assert big_json.data.person["mixed_cat"].tolist() == [big_int, 0.1]
    assert type(big_json.data.person["mixed_cat"].iloc[0]) is int

    # Stale numeric categories [0, 1] must NOT silently erase Boolean [True, False].
    stale_bool_cat = tmp_path / "stale_bool_cat.h5"
    with pd.HDFStore(stale_bool_cat, mode="w") as store:
        store.put(
            "person",
            pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "flag_cat": pd.Series([True, False], dtype=object),
                }
            ),
            format="fixed",
        )
        store.get_storer(
            "person"
        ).attrs._policyengine_nz_categorical_codec = json.dumps(
            {"flag_cat": {"categories": [0, 1], "ordered": False}}
        )
        store.put("family", pd.DataFrame({"family_id": [10, 20]}), format="fixed")
        store.put(
            "household",
            pd.DataFrame({"household_id": [1, 2], "household_weight": [1.0, 2.0]}),
            format="fixed",
        )
        store.put("_time_period", pd.Series([2026], dtype="int64"), format="table")
    with pytest.raises(ValueError, match="absent from declared categories"):
        MicrocosmNewZealandDataset(
            name="stale-bool-cat",
            description="stale numeric categories on bool column",
            filepath=str(stale_bool_cat),
            year=2026,
        ).load()


def test_wildcard_filters_incomplete_identity_restoration_and_uk_be_cross_country_safety(
    monkeypatch, nz_pilot_dataset, stub_source_runtime
):
    simulation = _run(
        nz_pilot_dataset,
        rulespec_root=stub_source_runtime,
        period=2025,
    )

    # Wildcard __all__ exclusions and frozenset filters MUST never leak data.
    wildcard_exc = json.loads(simulation.model_dump_json(exclude={"__all__": {"data"}}))
    assert "data" not in wildcard_exc["dataset"]
    assert "data" not in wildcard_exc["output_dataset"]

    nested_wildcard_exc = json.loads(
        simulation.model_dump_json(exclude={"dataset": {"data": {"__all__": {"data"}}}})
    )
    assert "data" not in nested_wildcard_exc["dataset"]["data"]["person"]
    assert "data" not in nested_wildcard_exc["dataset"]["data"]["family"]

    frozenset_inc = json.loads(
        simulation.model_dump_json(include={"dataset": {"data": frozenset({"person"})}})
    )
    assert set(frozenset_inc["dataset"]["data"]) == {"person"}

    # Overlapping wildcard __all__ + explicit dataset exclusions MUST compose
    # recursively so neither data nor index leaks.
    overlapping_exc = json.loads(
        simulation.model_dump_json(
            exclude={
                "__all__": {"data": {"person": {"data"}}},
                "dataset": {"data": {"person": {"index"}}},
            }
        )
    )
    assert "data" not in overlapping_exc["dataset"]["data"]["person"]
    assert "index" not in overlapping_exc["dataset"]["data"]["person"]
    assert "data" not in overlapping_exc["output_dataset"]["data"]["person"]

    # Combined wildcard __all__=True + narrower explicit dataset/output_dataset
    # selection MUST keep only the narrower explicit fields (never leaking data).
    combined_inc = json.loads(
        simulation.model_dump_json(
            include={"__all__": True, "dataset": {"name"}, "output_dataset": {"name"}}
        )
    )
    assert combined_inc["dataset"] == {"name": "microcosm-nz-test"}
    assert combined_inc["output_dataset"] == {"name": "microcosm-nz-test"}

    # Wildcard exclude __all__=True with narrower explicit dataset={"data"} MUST
    # keep dataset metadata, and include __all__={"name"} + dataset={"year"} MUST
    # keep BOTH name and year (matching native Pydantic).
    exc_all_override = json.loads(
        simulation.model_dump_json(exclude={"__all__": True, "dataset": {"data"}})
    )
    assert set(exc_all_override) == {"dataset"}
    assert exc_all_override["dataset"]["year"] == 2026
    assert "data" not in exc_all_override["dataset"]

    inc_all_union = json.loads(
        simulation.model_dump_json(include={"__all__": {"name"}, "dataset": {"year"}})
    )
    assert inc_all_union["dataset"] == {"name": "microcosm-nz-test", "year": 2026}
    assert inc_all_union["output_dataset"] == {"name": "microcosm-nz-test"}

    # round_trip=True with exclude_defaults=True AND with exclude_unset=True MUST
    # still restore NZ datasets + model and re-execute cleanly.
    for extra_kwargs in (
        {"round_trip": True, "exclude_defaults": True},
        {"round_trip": True, "exclude_unset": True},
    ):
        rt_payload = simulation.model_dump_json(**extra_kwargs)
        restored_rt = Simulation.model_validate_json(rt_payload)
        assert isinstance(restored_rt.dataset, MicrocosmNewZealandDataset)
        assert isinstance(restored_rt.output_dataset, MicrocosmNewZealandDataset)
        assert isinstance(restored_rt.tax_benefit_model_version, AxiomNewZealandPilot)
        restored_rt.run()
        assert restored_rt.output_dataset.policy_period == 2025

    # Full JSON round-trip succeeds and re-executes cleanly when runtime matches.
    dumped = simulation.model_dump_json()
    restored_ok = Simulation.model_validate_json(dumped)
    restored_ok.run()
    assert restored_ok.output_dataset.policy_period == 2025

    # Stripping runtime_provenance while leaving pinned version/id MUST fail closed.
    incomplete_payload = json.loads(
        simulation.model_dump_json(
            exclude={"tax_benefit_model_version": {"runtime_provenance"}}
        )
    )
    with pytest.raises(ValueError, match="Incomplete pinned"):
        Simulation.model_validate(incomplete_payload)

    # Full JSON round-trip MUST detect simulated runtime drift.
    changed = _make_test_provenance(simulation.tax_benefit_model_version.modules)
    changed["rulespec"]["new_zealand_tree_sha256"] = "d" * 64
    monkeypatch.setattr(
        nz_model_module,
        "_build_runtime_provenance",
        lambda _root, _modules: changed,
    )
    restored_drifted = Simulation.model_validate_json(dumped)
    with pytest.raises(RuntimeError, match="changed after"):
        restored_drifted.run()

    # Cross-country regression: populated UK AND Belgian Simulations MUST serialize
    # cleanly without PydanticSerializationError or leaking UK data_year_data.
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
    assert (
        json.loads(Simulation(dataset=be_ds).model_dump_json(include={"dataset"}))[
            "dataset"
        ]["year"]
        == 2026
    )
    # Belgian dataset dict (including policy_period) and full Belgian Simulation
    # JSON round-trip must NEVER be misrouted to NZ!
    be_unloaded = MicrocosmBelgiumDataset(
        name="be-unloaded", description="be unloaded", year=2026, policy_period=2025
    )
    be_reconstructed = Simulation(dataset=be_unloaded.model_dump(serialize_as_any=True))
    assert not isinstance(be_reconstructed.dataset, MicrocosmNewZealandDataset)
    assert Simulation(dataset=be_ds.model_dump()).dataset.year == 2026
    be_sim_full = Simulation(
        dataset=be_ds,
        tax_benefit_model_version=TaxBenefitModelVersion(
            model=TaxBenefitModel(id="axiom-rulespec-be"), version="test-be"
        ),
    )
    be_full_rt = Simulation.model_validate_json(be_sim_full.model_dump_json())
    assert not isinstance(be_full_rt.dataset, MicrocosmNewZealandDataset)
    assert be_full_rt.dataset.year == 2026

    # Filtered US-like dict carrying person/family/household without dataset_kind
    # must NEVER be misrouted to MicrocosmNewZealandDataset.
    us_filtered_dict = {
        "name": "us-filtered",
        "description": "filtered US dict",
        "year": 2026,
        "data": {"person": {}, "family": {}, "household": {}},
    }
    us_sim = Simulation(dataset=us_filtered_dict)
    assert not isinstance(us_sim.dataset, MicrocosmNewZealandDataset)
    assert (
        json.loads(us_sim.model_dump_json(include={"dataset"}))["dataset"]["data"] == {}
    )

    class _UKShapedDataset(Dataset):
        data_year_data: object = None

    uk_shaped = _UKShapedDataset(
        name="uk-shaped",
        description="uk-shaped regression",
        year=2026,
        data=be_ds.data,
        data_year_data=be_ds.data,
    )
    uk_sim = Simulation(dataset=uk_shaped)
    uk_dump_py = uk_sim.model_dump(exclude={"dataset": {"data"}})
    assert "data_year_data" not in uk_dump_py["dataset"]
    assert (
        json.loads(uk_sim.model_dump_json(include={"dataset"}))["dataset"]["year"]
        == 2026
    )


def test_json_decimal_index_nz_timestamps_bool_aliases_and_partial_column_lengths():
    # Decimal index [Decimal("2"), Decimal("10")], Pacific/Auckland DST-spanning
    # timestamps, mixed fractional precision, datetime64[ns], and object datetime.
    auckland_times = pd.Series(
        pd.to_datetime(
            ["2026-01-15T12:00:00.123456+13:00", "2026-06-15T12:00:00+12:00"],
            format="ISO8601",
            utc=True,
        )
    ).dt.tz_convert("dateutil/Pacific/Auckland")
    dt_index_dateutil = pd.DatetimeIndex(auckland_times, name="ts_idx")
    yr = NZYearData(
        person=MicroDataFrame(
            pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "age": [37, 78],
                    "flag": [True, False],
                    "birth_ns": pd.to_datetime(["1990-01-01", "1995-05-05"]).astype(
                        "datetime64[ns]"
                    ),
                    "nz_ts": auckland_times,
                    "obj_dt": pd.Series(
                        [
                            pd.Timestamp(
                                "2026-01-15 12:00:00.123456789",
                                tz="dateutil/Pacific/Auckland",
                            ),
                            np.datetime64("2026-06-15T12:00:00.987654321", "ns"),
                        ],
                        dtype=object,
                    ),
                    "person_weight": [2.0, 5.0],
                }
            ),
            weights="person_weight",
        ),
        family=MicroDataFrame(
            pd.DataFrame(
                {"family_id": [10, 20], "family_weight": [2.0, 5.0]},
                index=pd.Index([Decimal("2"), Decimal("10")], dtype=object, name="dec"),
            ),
            weights="family_weight",
        ),
        household=MicroDataFrame(
            pd.DataFrame(
                {"household_id": [1, 2], "household_weight": [2.0, 5.0]},
                index=dt_index_dateutil,
            ),
            weights="household_weight",
        ),
    )
    digest_before = nz_model_module._input_tables_sha256(
        pd.DataFrame(yr.person), pd.DataFrame(yr.family), pd.DataFrame(yr.household)
    )
    before_mapped = yr.map_to_entity("person", "family", columns=["age"])[
        "age"
    ].tolist()

    restored = NZYearData.model_validate_json(yr.model_dump_json())
    assert restored.family.index.tolist() == [Decimal("2"), Decimal("10")]
    assert all(isinstance(v, Decimal) for v in restored.family.index)
    assert (
        restored.map_to_entity("person", "family", columns=["age"])["age"].tolist()
        == before_mapped
    )
    assert str(restored.person["birth_ns"].dtype) == "datetime64[ns]"
    assert str(restored.person["nz_ts"].dtype.tz) == "Pacific/Auckland"
    assert restored.person["obj_dt"].iloc[0] == pd.Timestamp(
        "2026-01-15 12:00:00.123456789", tz="Pacific/Auckland"
    )
    assert str(restored.person["obj_dt"].iloc[0].tz) == "Pacific/Auckland"
    assert restored.person["obj_dt"].iloc[1] == np.datetime64(
        "2026-06-15T12:00:00.987654321", "ns"
    )
    digest_after = nz_model_module._input_tables_sha256(
        pd.DataFrame(restored.person),
        pd.DataFrame(restored.family),
        pd.DataFrame(restored.household),
    )
    assert digest_after == digest_before

    # Non-scalar nested dicts and structured NumPy np.void cells must fail closed.
    struct_val = np.array([(float("inf"),)], dtype=[("score", "f8")])[0]
    for bad_obj in ({"score": float("inf")}, {"__nonfinite__": "inf"}, struct_val):
        bad_yr = NZYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [1],
                        "person_household_id": [1],
                        "person_family_id": [10],
                        "bad_obj": pd.Series([bad_obj], dtype=object),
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
        )
        with pytest.raises(ValueError, match="unsupported non-scalar value"):
            bad_yr.model_dump_json()

    # Ordered CategoricalIndex ["z", "a"] and MultiIndex preserve exact order/names.
    yr_idx = NZYearData(
        person=MicroDataFrame(
            pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "age": [37, 78],
                    "person_weight": [2.0, 5.0],
                }
            ),
            weights="person_weight",
        ),
        family=MicroDataFrame(
            pd.DataFrame(
                {"family_id": [10, 20], "family_weight": [2.0, 5.0]},
                index=pd.CategoricalIndex(
                    ["z", "a"], categories=["z", "a"], ordered=True, name="tier"
                ),
            ),
            weights="family_weight",
        ),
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
    yr_idx_rt = NZYearData.model_validate_json(yr_idx.model_dump_json())
    assert yr_idx_rt.family.index.categories.tolist() == ["z", "a"]
    assert yr_idx_rt.family.index.ordered is True
    assert list(yr_idx_rt.household.index.names) == ["region", "slot"]
    assert (
        yr_idx_rt.map_to_entity("person", "family", columns=["age"])["age"].tolist()
        == yr_idx.map_to_entity("person", "family", columns=["age"])["age"].tolist()
    )

    # NumPy bool aliases ("|b1", "?") MUST reject string "False".
    for alias in ("|b1", "?"):
        payload = json.loads(yr.model_dump_json())
        payload["person"]["dtypes"]["flag"] = alias
        payload["person"]["data"]["flag"] = ["False", "True"]
        with pytest.raises(ValueError, match="non-boolean value"):
            NZYearData.model_validate(payload)

    # Unequal column lengths in partially filtered JSON MUST fail closed.
    truncated = json.loads(yr.model_dump_json())
    truncated["person"]["data"]["age"] = [78]
    with pytest.raises(ValueError, match="has length 1, expected 2"):
        NZYearData.model_validate(truncated)


def test_dataset_validation_enforces_frame_invariants_periods_and_structural_owners(
    tmp_path, nz_pilot_dataset
):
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
        with pytest.raises(ValueError, match="_time_period"):
            MicrocosmNewZealandDataset(
                name=f"bad-{label}",
                description="invalid _time_period",
                filepath=str(bad_h5),
                year=2026,
            ).load()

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

    # Empty family, unsorted household IDs, and module validation regressions.
    empty_fam = MicrocosmNewZealandDataset(
        name="empty-fam",
        description="empty family",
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
                pd.DataFrame({"household_id": [1], "household_weight": [1.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="empty family_id"):
        empty_fam.save()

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
                pd.DataFrame({"household_id": [2, 1], "household_weight": [1.0, 2.0]}),
                weights="household_weight",
            ),
        ),
    )
    with pytest.raises(ValueError, match="strictly increasing"):
        unsorted_hh.save()


def test_model_validation_and_cache_isolation(nz_pilot_dataset, stub_source_runtime):
    with pytest.raises(ValueError, match="at least one module"):
        AxiomNewZealandPilot(rulespec_root=str(stub_source_runtime), modules=[])
    with pytest.raises(ValueError, match="Unknown New Zealand module"):
        AxiomNewZealandPilot(
            rulespec_root=str(stub_source_runtime), modules=["nonexistent"]
        )
    with pytest.raises(ValueError, match="Duplicate New Zealand module"):
        AxiomNewZealandPilot(
            rulespec_root=str(stub_source_runtime),
            modules=["acc_earners_levy", "acc_earners_levy"],
        )

    # NZ ensure() must NOT pollute the shared Simulation._cache across countries.
    shared_id = "shared-nz-be-cache-id"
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


def test_microcosm_frame_interop_round_trips_both_writers_decimals_and_weights(
    tmp_path, nz_pilot_dataset
):
    pytest.importorskip(
        "microcosm.frame",
        reason="microcosm-frame is an unpublished source dependency",
    )
    from microcosm.frame.adapters.axiom import AxiomEntityTableDataset

    # 1. NZ writer -> BOTH Microcosm reader and NZ reader get exact Decimals & weights.
    current = AxiomEntityTableDataset(file_path=nz_pilot_dataset.filepath)
    assert current.time_period == 2026
    assert set(current.tables) == {"person", "family", "household"}
    decimals = current.tables["family"]["family_income_exact"].tolist()
    assert decimals == [Decimal("50000.00"), Decimal("12345.67")]
    assert all(isinstance(v, Decimal) for v in decimals)

    nz_pilot_dataset.load()
    nz_decimals = nz_pilot_dataset.data.family["family_income_exact"].tolist()
    assert nz_decimals == [Decimal("50000.00"), Decimal("12345.67")]
    assert all(isinstance(v, Decimal) for v in nz_decimals)
    np.testing.assert_array_equal(
        nz_pilot_dataset.data.family["family_weight"], FAMILY_WEIGHTS
    )
    np.testing.assert_array_equal(
        nz_pilot_dataset.data.person["person_weight"], PERSON_WEIGHTS
    )

    # 2. Microcosm's AxiomEntityTableDataset.save() WITH categorical sex column
    # (/person/meta/sex/meta/table) AND Auckland timezone column -> NZ load() -> NZ save()!
    from microcosm.frame import Frame, WeightKind, Weights
    from microcosm.frame.adapters.axiom import NZ_SCHEMA

    mc_path = tmp_path / "from_microcosm_cat.h5"
    AxiomEntityTableDataset(
        tables={
            "person": pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "sex": pd.Categorical(["female", "male"]),
                    "acc_earnings_for_earners_levy": [0.0, 100_000.0],
                }
            ),
            "family": pd.DataFrame(
                {"family_id": [10, 20], "family_household_id": [1, 2]}
            ),
            "household": pd.DataFrame(
                {"household_id": [1, 2], "household_weight": [2.0, 5.0]}
            ),
        },
        time_period=2026,
    ).save(mc_path)
    from_mc = MicrocosmNewZealandDataset(
        name="from-microcosm",
        description="written by AxiomEntityTableDataset with categorical",
        filepath=str(mc_path),
        year=2026,
    )
    from_mc.load()
    # Add Auckland tz-aware timestamp, save, reload, and save again (verifies tz attr).
    from_mc.data.person["nz_ts"] = pd.Series(
        pd.to_datetime(
            ["2026-01-15T12:00:00+13:00", "2026-06-15T12:00:00+12:00"],
            format="ISO8601",
            utc=True,
        )
    ).dt.tz_convert("Pacific/Auckland")
    from_mc.save()
    from_mc.load()
    from_mc.save()

    # Unrelated table under /person/meta/person_id/meta for non-categorical
    # person_id MUST be detected as unmanaged and refused on save().
    fake_meta_path = tmp_path / "fake_meta_noncat.h5"
    AxiomEntityTableDataset(
        tables={
            "person": pd.DataFrame(
                {
                    "person_id": [1, 2],
                    "person_household_id": [1, 2],
                    "person_family_id": [10, 20],
                    "sex": pd.Categorical(["female", "male"]),
                }
            ),
            "family": pd.DataFrame({"family_id": [10, 20]}),
            "household": pd.DataFrame(
                {"household_id": [1, 2], "household_weight": [2.0, 5.0]}
            ),
        },
        time_period=2026,
    ).save(fake_meta_path)
    with pd.HDFStore(fake_meta_path, mode="a") as store:
        store.put(
            "/person/meta/person_id/meta",
            pd.DataFrame({"secret": [1, 2]}),
            format="table",
        )
    before_fake_meta = fake_meta_path.read_bytes()
    ds_fake_meta = MicrocosmNewZealandDataset(
        name="fake-meta",
        description="non-categorical meta table",
        filepath=str(fake_meta_path),
        year=2026,
    )
    ds_fake_meta.load()
    with pytest.raises(ValueError, match="unmanaged tables or attributes"):
        ds_fake_meta.save()
    assert fake_meta_path.read_bytes() == before_fake_meta

    reopened = AxiomEntityTableDataset(file_path=mc_path)
    assert reopened.time_period == 2026
    assert set(reopened.tables) == {"person", "family", "household"}
    frame = Frame(
        {
            "person": reopened.tables["person"],
            "family": reopened.tables["family"],
            "household": reopened.tables["household"].drop(
                columns=["household_weight"]
            ),
        },
        NZ_SCHEMA,
        {
            "household": Weights(
                values=reopened.tables["household"]["household_weight"].to_numpy(),
                kind=WeightKind.CALIBRATED,
            )
        },
    )
    np.testing.assert_array_equal(frame.resolve_weights("family").values, [2.0, 5.0])
    np.testing.assert_array_equal(frame.resolve_weights("person").values, [2.0, 5.0])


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
