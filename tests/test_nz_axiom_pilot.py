"""Exercise the NZ adapter with a stub engine and optional Microcosm and Axiom runs."""

import os
import runpy
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from policyengine.core import Dynamic, Policy, RowFilterStrategy, Simulation
from policyengine.core import simulation as simulation_module
from policyengine.core.cache import LRUCache
from policyengine.tax_benefit_models.be import (
    AxiomBelgiumPilot,
    MicrocosmBelgiumDataset,
)
from policyengine.tax_benefit_models.be.model import be_model
from policyengine.tax_benefit_models.nz import (
    ACC_EARNERS_LEVY_EXCLUDING_GST,
    ACC_EARNERS_LEVY_INCLUDING_GST,
    DEFAULT_NZ_MODULES,
    INCOME_TAX_BEFORE_CREDITS,
    NZ_MODULE_BINDINGS,
    AxiomNewZealandPilot,
    MicrocosmNewZealandDataset,
    nz_tax_year_bounds,
)
from policyengine.tax_benefit_models.nz import model as nz

ACC = "acc_earners_levy"
TAX = "income_tax_schedule_1"
CREDITS = "family_tax_credits"
CREDIT = "family_tax_credit_after_abatement"
EARNINGS = "acc_earnings_for_earners_levy"
INCOMES = [0.0, 15_600.0, 53_500.0, 100_000.0]
WEIGHTS = {"person": [5.0, 2.0, 5.0, 5.0], "family": [5.0, 2.0, 5.0]}
METADATA = {"build_id": "test", "calibration": {"kind": "calibrated"}}


@pytest.fixture
def tables():
    return {
        "person": pd.DataFrame(
            {
                "person_id": [4, 3, 1, 2],
                "person_household_id": [2, 1, 2, 2],
                "person_family_id": [10, 20, 10, 30],
                EARNINGS: INCOMES,
            }
        ),
        "family": pd.DataFrame(
            {"family_id": [10, 20, 30], "family_household_id": [2, 1, 2]}
        ),
        "household": pd.DataFrame(
            {"household_id": [1, 2], "household_weight": [2.0, 5.0]}
        ),
    }


def _dataset(path):
    return MicrocosmNewZealandDataset(
        name="test",
        description="Three families in two households",
        filepath=str(path),
        year=2026,
        metadata=deepcopy(METADATA),
    )


def _write(path, tables, *, year=2026):
    with pd.HDFStore(path, mode="w") as store:
        for entity, table in tables.items():
            store[entity] = table
        store["_time_period"] = pd.Series([year])
    return _dataset(path)


@pytest.fixture
def dataset(tmp_path, tables):
    return _write(tmp_path / "nz.h5", tables)


class FakeFrame:
    def __init__(self, tables, schema, weights):
        assert schema == "NZ"
        assert set(weights) == {"household"}
        assert weights["household"].kind == "calibrated"
        np.testing.assert_array_equal(weights["household"].values, [2.0, 5.0])
        for name, table in tables.items():
            assert f"{name}_weight" not in table
        self.tables = tables

    def resolve_weights(self, entity):
        return SimpleNamespace(values=np.array(WEIGHTS[entity]))


class FakeEngine:
    calls = []

    def __init__(self, module, *, schema, rulespec_roots, periods, nesting):
        assert schema == "NZ"
        assert nesting == {"family": "household"}
        self.path = module.relative_to(rulespec_roots[0]).as_posix()
        self.periods = periods

    def materialize(self, frame, variables, period):
        self.calls.append((self.path, variables, period, self.periods[period]))
        person = frame.tables["person"]
        if self.path.endswith("earners_levy.yaml"):
            earnings = person[EARNINGS].to_numpy()
            values = {
                ACC_EARNERS_LEVY_INCLUDING_GST: earnings * 0.02,
                ACC_EARNERS_LEVY_EXCLUDING_GST: earnings * 0.01,
            }
        elif self.path.endswith("individual_income_tax.yaml"):
            values = {
                INCOME_TAX_BEFORE_CREDITS: person["taxable_income"].to_numpy() * 0.2
            }
        elif self.path.endswith("family_scheme/tax_credits.yaml"):
            values = {CREDIT: np.array([100, 200, 300])}
        else:
            raise AssertionError(self.path)
        return {name: values[name] for name in variables}


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path / "rulespec-nz"
    for binding in NZ_MODULE_BINDINGS.values():
        module = root / binding.rulespec_path
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text("rules: []\n")

    # Use real content hashes over tiny local stand-ins for the runtime.
    package = tmp_path / "runtime"
    package.mkdir()
    (package / "adapter.py").write_text("# adapter")
    (package / "dense.so").write_bytes(b"compiled")

    def spec(name):
        binary = name == "axiom_rules_engine_dense"
        return SimpleNamespace(
            origin=str(package / ("dense.so" if binary else "adapter.py")),
            submodule_search_locations=[str(package)]
            if name == "microcosm.frame"
            else None,
        )

    monkeypatch.setattr(nz, "find_spec", spec)
    monkeypatch.setattr(nz, "_distribution_version", lambda name: "0.1.0")
    monkeypatch.setattr(FakeEngine, "calls", [])
    monkeypatch.setattr(
        nz,
        "_load_axiom_runtime",
        lambda: (
            FakeFrame,
            SimpleNamespace(CALIBRATED="calibrated"),
            SimpleNamespace,
            "NZ",
            {"family": "household"},
            FakeEngine,
            SimpleNamespace,
        ),
    )
    return root


def _simulation(dataset, root, **kwargs):
    model = AxiomNewZealandPilot(rulespec_root=str(root), **kwargs)
    return Simulation(dataset=dataset, tax_benefit_model_version=model)


def test_ensure_recomputes_across_runs_and_countries(dataset, runtime, monkeypatch):
    monkeypatch.setattr(simulation_module, "_cache", LRUCache(max_size=2))
    pilot = _simulation(dataset, runtime)
    pilot.ensure()
    first = pilot.output_dataset
    dataset.data.person[EARNINGS] = [0.0] * 4
    pilot.ensure()
    assert first.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].sum() > 0
    assert pilot.output_dataset.data.person[ACC_EARNERS_LEVY_INCLUDING_GST].sum() == 0

    belgian = MicrocosmBelgiumDataset(name="be", description="Belgium", year=2026)

    def run_belgium(self, simulation):
        simulation.output_dataset = belgian

    monkeypatch.setattr(AxiomBelgiumPilot, "run", run_belgium)
    other = Simulation(
        id=pilot.id,
        dataset=belgian,
        tax_benefit_model_version=AxiomBelgiumPilot.model_construct(
            model=be_model, version="stub"
        ),
    )
    other.ensure()
    assert other.output_dataset is belgian
    pilot.ensure()
    assert isinstance(pilot.output_dataset, MicrocosmNewZealandDataset)
    assert len(FakeEngine.calls) == 3


def test_tax_year_bounds_and_module_bindings(runtime):
    assert nz_tax_year_bounds(2026) == ("2026-04-01", "2027-03-31", "tax_year")
    for invalid in (True, 2026.0, "2026"):
        with pytest.raises(ValueError, match="integer"):
            nz_tax_year_bounds(invalid)
    for invalid in (1899, 2201):
        with pytest.raises(ValueError, match="range"):
            nz_tax_year_bounds(invalid)
    with pytest.raises(ValueError, match="integer"):
        AxiomNewZealandPilot(rulespec_root=str(runtime), period=2026.0)

    assert DEFAULT_NZ_MODULES == (ACC,)
    assert set(NZ_MODULE_BINDINGS) == {
        ACC,
        TAX,
        CREDITS,
        "individual_credits",
        "main_benefits_rates",
        "nz_super",
        "winter_energy_payment",
        "accommodation_supplement",
        "childcare_assistance",
    }
    for name, binding in NZ_MODULE_BINDINGS.items():
        assert binding.module_id == name
        assert binding.rulespec_path.startswith("nz/")
        assert binding.default_outputs
        family = name in (CREDITS, "accommodation_supplement")
        assert binding.entity == ("family" if family else "person")
    assert NZ_MODULE_BINDINGS[ACC].default_outputs == (
        ACC_EARNERS_LEVY_INCLUDING_GST,
        ACC_EARNERS_LEVY_EXCLUDING_GST,
    )
    assert NZ_MODULE_BINDINGS[TAX].default_outputs == (INCOME_TAX_BEFORE_CREDITS,)
    assert CREDIT in NZ_MODULE_BINDINGS[CREDITS].default_outputs


@pytest.mark.parametrize(
    "modules, overrides, message",
    [
        ([], None, "at least one module"),
        (["unknown"], None, "Unknown New Zealand module"),
        ([ACC, ACC], None, "Duplicate New Zealand module"),
        ([ACC], {TAX: ["tax"]}, "unselected modules"),
        ([ACC], {ACC: []}, "at least one variable"),
        ([ACC, TAX], {ACC: ["x"], TAX: ["x"]}, "Duplicate output"),
    ],
)
def test_module_validation(runtime, modules, overrides, message):
    with pytest.raises(ValueError, match=message):
        AxiomNewZealandPilot(
            rulespec_root=str(runtime), modules=modules, output_variables=overrides
        )


def test_weighted_modules_and_run_metadata(dataset, runtime):
    path = Path(dataset.filepath)
    digest = sha256(path.read_bytes()).hexdigest()
    dataset.load()
    assert dataset.source_file_sha256 == digest
    path.write_bytes(b"replaced after load")
    dataset.data.person["taxable_income"] = INCOMES
    modules = [ACC, TAX, CREDITS]
    simulation = _simulation(
        dataset,
        runtime,
        period=2025,
        modules=modules,
        output_variables={CREDITS: [CREDIT]},
    )
    simulation.run()
    result = simulation.output_dataset
    assert result.is_output_dataset and result.filepath is None
    assert (result.year, result.policy_period) == (2026, 2025)
    for entity, expected in WEIGHTS.items():
        table = result.data.entity_data[entity]
        np.testing.assert_array_equal(table[f"{entity}_weight"], expected)
    assert result.data.person[INCOME_TAX_BEFORE_CREDITS].sum() == 159_740
    assert result.data.family[CREDIT].sum() == 2_400
    assert INCOME_TAX_BEFORE_CREDITS not in dataset.data.person
    assert CREDIT not in dataset.data.family
    assert dataset.metadata == METADATA
    assert result.metadata["calibration"] == METADATA["calibration"]

    model = simulation.tax_benefit_model_version
    outputs = {
        ACC: [ACC_EARNERS_LEVY_INCLUDING_GST, ACC_EARNERS_LEVY_EXCLUDING_GST],
        TAX: [INCOME_TAX_BEFORE_CREDITS],
        CREDITS: [CREDIT],
    }
    bounds = {"start": "2025-04-01", "end": "2026-03-31", "kind": "tax_year"}
    assert FakeEngine.calls == [
        (
            NZ_MODULE_BINDINGS[name].rulespec_path,
            outputs[name],
            2025,
            SimpleNamespace(**bounds),
        )
        for name in modules
    ]
    (run,) = result.metadata["policyengine_axiom_runs"]
    assert run == {
        "dataset_year": 2026,
        "policy_period": 2025,
        "tax_year_bounds": bounds,
        "model_version": model.version,
        "provenance": model.runtime_provenance,
        "configuration": {"modules": modules, "output_variables": outputs},
        "inputs": {
            "source_file_sha256": digest,
            "input_tables_sha256": run["inputs"]["input_tables_sha256"],
        },
    }
    assert len(run["inputs"]["input_tables_sha256"]) == 64
    simulation.save()
    assert path.read_bytes() == b"replaced after load"
    with pytest.raises(FileNotFoundError, match="recomputed"):
        simulation.load()


def test_input_digest_tracks_in_memory_data_and_schema(dataset, runtime):
    simulation = _simulation(dataset, runtime)
    dataset.load()
    hashes = set()
    # Equal positive integers hash identically across widths in pandas.
    narrow = np.full(4, 2, dtype=np.int32)
    for column, value in [("x", 1), ("x", 2), ("x", narrow), ("y", narrow)]:
        data = dataset.data.person
        if column == "y":
            del data["x"]
        data[column] = value
        simulation.run()
        result = simulation.output_dataset
        assert result.policy_period == 2026
        inputs = result.metadata["policyengine_axiom_runs"][0]["inputs"]
        assert inputs["source_file_sha256"] == dataset.source_file_sha256
        hashes.add(inputs["input_tables_sha256"])
    assert len(hashes) == 4


@pytest.mark.parametrize("entity", ["person", "family"])
def test_exact_frame_weight_agreement(dataset, runtime, monkeypatch, entity):
    wrong = WEIGHTS[entity].copy()
    wrong[0] = np.nextafter(wrong[0], np.inf)
    monkeypatch.setitem(WEIGHTS, entity, wrong)
    with pytest.raises(ValueError, match=f"resolve_weights.*{entity}"):
        _simulation(dataset, runtime).run()
    assert not FakeEngine.calls


@pytest.mark.parametrize(
    "entity, column",
    [
        ("person", "person_id"),
        ("person", "person_family_id"),
        ("person", "person_household_id"),
        ("family", "family_id"),
        ("household", "household_id"),
        ("household", "household_weight"),
    ],
)
def test_missing_required_column(tmp_path, tables, entity, column):
    del tables[entity][column]
    with pytest.raises(ValueError, match=f"missing required column.*{column}"):
        _write(tmp_path / "missing.h5", tables).load()


@pytest.mark.parametrize("entity", ["person", "family", "household"])
@pytest.mark.parametrize("invalid, message", [(None, "null"), (1, "unique")])
def test_invalid_ids(tmp_path, tables, entity, invalid, message):
    column = f"{entity}_id"
    table = tables[entity]
    ids = table[column].tolist()
    ids[0] = None if invalid is None else ids[1]
    tables[entity] = table.assign(**{column: ids})
    with pytest.raises(ValueError, match=f"{column}.*{message}"):
        _write(tmp_path / "bad-id.h5", tables).load()


@pytest.mark.parametrize(
    "entity, column, values, message",
    [
        ("person", "person_family_id", [99, 20, 10, 30], "person_family_id.*resolve"),
        (
            "person",
            "person_household_id",
            [99, 1, 2, 2],
            "person_household_id.*resolve",
        ),
        ("person", "person_family_id", [None, 20, 10, 30], "person_family_id.*null"),
        ("person", "person_household_id", [None, 1, 2, 2], "person_household_id.*null"),
        ("person", "person_household_id", [1, 1, 2, 2], "span multiple households"),
        ("person", "person_family_id", [10, 20, 10, 10], "at least one person"),
        ("family", "family_household_id", [1, 1, 2], "family_household_id.*match"),
        ("family", "family_household_id", [2, None, 2], "family_household_id.*match"),
        ("household", "household_weight", [None, 5], "household_weight.*null"),
        ("household", "household_weight", [-1, 5], "non-negative"),
        ("household", "household_weight", [np.inf, 5], "finite"),
        ("household", "household_weight", [0, 0], "positive total"),
        ("person", "person_weight", [5, 2, 5, 5.0000001], "person_weight.*exactly"),
        ("family", "family_weight", [5, 2, 5.0000001], "family_weight.*exactly"),
    ],
)
def test_invalid_membership_or_weights(
    tmp_path, tables, entity, column, values, message
):
    tables[entity][column] = values
    with pytest.raises(ValueError, match=message):
        _write(tmp_path / "invalid.h5", tables).load()


def test_exact_id_lookup_and_optional_family_link(tmp_path, tables):
    del tables["family"]["family_household_id"]
    big = 2**53
    tables["household"]["household_id"] = np.array([big, big + 1], dtype=np.uint64)
    tables["person"]["person_household_id"] = [big + 1, big, big + 1, big + 1]
    for name, weights in WEIGHTS.items():
        tables[name][f"{name}_weight"] = weights
    dataset = _write(tmp_path / "exact.h5", tables)
    dataset.load()
    for name, weights in WEIGHTS.items():
        np.testing.assert_array_equal(
            dataset.data.entity_data[name][f"{name}_weight"], weights
        )


@pytest.mark.parametrize(
    "period",
    [
        None,
        pd.Series([2026.0]),
        pd.Series([2026, 2026]),
        pd.DataFrame({"year": [2026]}),
    ],
)
def test_required_integer_period(dataset, period):
    with pd.HDFStore(dataset.filepath, mode="a") as store:
        del store["_time_period"]
        if period is not None:
            store["_time_period"] = period
    with pytest.raises(ValueError, match="_time_period"):
        dataset.load()


@pytest.mark.parametrize(
    "year, error", [(2027, "period mismatch"), (2026, "non-negative")]
)
def test_failed_reload_preserves_state(tmp_path, tables, year, error):
    dataset = _write(tmp_path / "first.h5", tables)
    dataset.load()
    original = dataset.data
    digest = dataset.source_file_sha256
    tables["person"][EARNINGS] = [1, 2, 3, 4]
    if year == dataset.year:
        tables["household"]["household_weight"] = [-1, 3]
    replacement = _write(tmp_path / "other.h5", tables, year=year)
    dataset.filepath = replacement.filepath
    assert sha256(Path(dataset.filepath).read_bytes()).hexdigest() != digest
    with pytest.raises(ValueError, match=error):
        dataset.load()
    assert dataset.data is original
    np.testing.assert_array_equal(dataset.data.person[EARNINGS], INCOMES)
    assert dataset.source_file_sha256 == digest


def test_missing_input_path_and_tables(dataset):
    without_path = dataset.model_copy(update={"filepath": None})
    with pytest.raises(ValueError, match="filepath"):
        without_path.load()
    for entity in ("person", "family", "household"):
        with pd.HDFStore(dataset.filepath, mode="a") as store:
            table = store[entity]
            del store[entity]
        with pytest.raises(ValueError, match=f"missing.*{entity}"):
            dataset.load()
        with pd.HDFStore(dataset.filepath, mode="a") as store:
            store[entity] = table


def test_only_encoded_tables_require_microcosm(dataset, monkeypatch):
    monkeypatch.setitem(sys.modules, "microcosm.frame.materialize", None)
    dataset.load()
    with pd.HDFStore(dataset.filepath, mode="a") as store:
        store.get_storer("family").attrs._microcosm_frame_table_codec = "{}"
    with pytest.raises(ImportError, match="family.*microcosm-frame"):
        dataset.load()


def test_dataset_is_load_only(dataset):
    dataset.load()
    with pytest.raises(NotImplementedError, match="Microcosm.*recomputed"):
        dataset.save()


@pytest.mark.parametrize(
    "field, value",
    [
        ("policy", Policy(name="reform")),
        ("dynamic", Dynamic(name="overlay")),
        (
            "scoping_strategy",
            RowFilterStrategy(variable_name="household_id", variable_value=1),
        ),
        ("extra_variables", {"person": ["extra"]}),
    ],
)
def test_unsupported_controls(dataset, runtime, field, value):
    model = AxiomNewZealandPilot(rulespec_root=str(runtime))
    simulation = Simulation(
        dataset=dataset, tax_benefit_model_version=model, **{field: value}
    )
    with pytest.raises(NotImplementedError, match=f"Simulation.{field}"):
        simulation.run()
    assert not FakeEngine.calls


def test_rejects_wrong_dataset_and_derived_results(dataset, runtime):
    other = MicrocosmBelgiumDataset(name="be", description="Belgium", year=2026)
    with pytest.raises(TypeError, match="MicrocosmNewZealandDataset"):
        _simulation(other, runtime).run()
    pilot = _simulation(dataset, runtime)
    pilot.run()
    with pytest.raises(ValueError, match="derived output"):
        _simulation(pilot.output_dataset, runtime, period=2025).run()


def test_in_memory_guards(dataset, runtime, monkeypatch):
    dataset.load()
    dataset.data.person["person_weight"] = [1.0] * 4
    with pytest.raises(ValueError, match="person_weight.*exactly"):
        _simulation(dataset, runtime).run()
    dataset.load()
    dataset.metadata["policyengine_axiom_runs"] = "invalid"
    with pytest.raises(ValueError, match="must be a list"):
        _simulation(dataset, runtime).run()
    dataset.load()
    dataset.data.family[ACC_EARNERS_LEVY_INCLUDING_GST] = 0
    with pytest.raises(ValueError, match="collides"):
        _simulation(dataset, runtime).run()
    dataset.load()
    monkeypatch.setattr(
        FakeEngine,
        "materialize",
        lambda self, frame, variables, period: {v: [1] for v in variables},
    )
    with pytest.raises(
        ValueError, match="acc_earners_levy output.*length 1, expected 4 for person"
    ):
        _simulation(dataset, runtime).run()


@pytest.mark.parametrize("changed", ["rules", "adapter.py", "dense.so"])
def test_content_identity_and_provenance_drift(dataset, runtime, changed):
    pilot = _simulation(dataset, runtime, id="override", version="override")
    model = pilot.tax_benefit_model_version
    assert model.id == f"axiom-rulespec-nz@{model.version}"
    assert model.version.startswith("rulespec-nz@")
    if changed == "rules":
        path = runtime / NZ_MODULE_BINDINGS[TAX].rulespec_path
    else:
        path = runtime.parent / "runtime" / changed
    path.write_bytes(b"changed")
    assert (
        _simulation(dataset, runtime).tax_benefit_model_version.version != model.version
    )
    with pytest.raises(RuntimeError, match="changed after"):
        pilot.ensure()
    assert not FakeEngine.calls


def test_missing_rules_and_native_package(runtime, monkeypatch):
    module = runtime / NZ_MODULE_BINDINGS[ACC].rulespec_path
    module.unlink()
    with pytest.raises(FileNotFoundError, match="rulespec-nz module"):
        AxiomNewZealandPilot(rulespec_root=str(runtime))

    package = runtime.parent / "runtime"
    spec = SimpleNamespace(submodule_search_locations=[str(package)])
    monkeypatch.setattr(nz, "find_spec", lambda name: spec)
    first = nz._package_tree_sha256("dense", native=True)
    binary = package / "dense.so"
    binary.write_bytes(b"new binary")
    assert nz._package_tree_sha256("dense", native=True) != first
    binary.unlink()
    with pytest.raises(ImportError, match="compiled extension"):
        nz._package_tree_sha256("dense", native=True)


def test_runtime_content_must_be_hashable(tmp_path, monkeypatch):
    with pytest.raises(FileNotFoundError, match="RuleSpec YAML"):
        nz._rulespec_tree_sha256(tmp_path)
    monkeypatch.setattr(nz, "find_spec", lambda name: None)
    with pytest.raises(ImportError, match="cannot locate"):
        nz._module_sha256("missing")
    spec = SimpleNamespace(origin=None, submodule_search_locations=[str(tmp_path)])
    monkeypatch.setattr(nz, "find_spec", lambda name: spec)
    with pytest.raises(ImportError, match="hashable file"):
        nz._module_sha256("empty")
    with pytest.raises(ImportError, match="Python source"):
        nz._package_tree_sha256("empty")
    spec.submodule_search_locations = None
    shim = tmp_path / "dense.py"
    shim.write_text("# Python shim")
    spec.origin = str(shim)
    with pytest.raises(ImportError, match="binary"):
        nz._package_tree_sha256("dense", native=True)


def test_example_script(dataset, runtime, monkeypatch, capsys):
    monkeypatch.setenv("MICROCOSM_NZ_DATASET", dataset.filepath)
    monkeypatch.setenv("RULESPEC_NZ_ROOT", str(runtime))
    script = Path(__file__).resolve().parents[1] / "examples/new_zealand_axiom_pilot.py"
    result = runpy.run_path(str(script))
    assert result["acc_incl"] == pytest.approx(15_974)
    assert result["acc_excl"] == pytest.approx(7_987)
    assert "TY2026-27" in capsys.readouterr().out


def test_microcosm_frame_interop(tmp_path, tables, monkeypatch):
    mc = pytest.importorskip("microcosm.frame")
    from microcosm.frame import materialize
    from microcosm.frame.adapters.axiom import NZ_SCHEMA, AxiomEntityTableDataset

    path = tmp_path / "microcosm.h5"
    flags = pd.Series([True, pd.NA, False, True], dtype="boolean", name="eligible")
    tables["person"]["eligible"] = flags
    AxiomEntityTableDataset(tables=tables, time_period=2026).save(path)

    read = materialize.read_frame_table
    calls = []

    def observed(store, key):
        calls.append(key)
        return read(store, key)

    monkeypatch.setattr(materialize, "read_frame_table", observed)
    dataset = _dataset(path)
    dataset.load()
    assert calls == ["person"]
    # Microcosm restores object-backed Python booleans with explicit pd.NA.
    restored = pd.DataFrame(dataset.data.person)["eligible"]
    pd.testing.assert_series_equal(restored, flags.astype(object))
    weights = mc.Weights(
        values=tables["household"].pop("household_weight").to_numpy(),
        kind=mc.WeightKind.CALIBRATED,
    )
    unweighted = {
        name: pd.DataFrame(table).drop(columns=[f"{name}_weight"])
        for name, table in dataset.data.entity_data.items()
    }
    frame = mc.Frame(unweighted, NZ_SCHEMA, {"household": weights})
    for entity in ("person", "family"):
        np.testing.assert_array_equal(
            dataset.data.entity_data[entity][f"{entity}_weight"],
            frame.resolve_weights(entity).values,
        )


@pytest.mark.skipif(
    os.environ.get("RUN_NZ_AXIOM_INTEGRATION") != "1",
    reason="Set RUN_NZ_AXIOM_INTEGRATION=1 with compatible Microcosm and Axiom sources.",
)
def test_real_source_stack_computes_nz_acc_and_income_tax(dataset):
    root = Path(os.environ.get("RULESPEC_NZ_ROOT", "~/TheAxiomFoundation/rulespec-nz"))
    dataset.load()
    dataset.data.person["taxable_income"] = INCOMES
    pilot = _simulation(dataset, root, period=2026, modules=[ACC, TAX])
    pilot.run()
    person = pd.DataFrame(pilot.output_dataset.data.person)
    tax = person[INCOME_TAX_BEFORE_CREDITS].to_numpy()
    acc = person[ACC_EARNERS_LEVY_INCLUDING_GST].to_numpy()
    np.testing.assert_allclose(tax, [0.0, 1638.0, 8270.5, 22877.5], atol=1e-6)
    np.testing.assert_allclose(acc, [0.0, 273.0, 936.25, 1750.0], atol=1e-6)
