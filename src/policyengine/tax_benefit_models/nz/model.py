"""Run selected rulespec-nz modules over a Microcosm-NZ population.

The Axiom engine applies New Zealand tax years from 1 April through 31 March.
Each run records its inputs, module configuration and runtime provenance.
"""

import json
from copy import deepcopy
from hashlib import sha256
from importlib import metadata as importlib_metadata
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Optional

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict

from policyengine.core import TaxBenefitModel, TaxBenefitModelVersion

from .datasets import MicrocosmNewZealandDataset, NZYearData, _weighted_tables

if TYPE_CHECKING:
    from policyengine.core.simulation import Simulation

INCOME_TAX_BEFORE_CREDITS = "individual_income_tax_before_credits"
ACC_EARNERS_LEVY_INCLUDING_GST = "acc_standard_earners_levy_including_gst"
ACC_EARNERS_LEVY_EXCLUDING_GST = "acc_standard_earners_levy_excluding_gst"

_NATIVE_EXTENSION_SUFFIXES: frozenset[str] = frozenset(
    {".so", ".pyd", ".dll", ".dylib"}
)


class NZModuleBinding(BaseModel):
    """Declarative binding from a rulespec-nz YAML module to a Microcosm entity."""

    model_config = ConfigDict(frozen=True)

    module_id: str
    rulespec_path: str
    entity: str
    default_outputs: tuple[str, ...]
    description: str


# Note: familyboost_tax_credit (Income Tax Act 2007 Subpart MH) is a quarterly
# credit and is intentionally omitted here until quarterly execution and
# four-quarter aggregation are implemented.
NZ_MODULE_BINDINGS: dict[str, NZModuleBinding] = {
    binding.module_id: binding
    for binding in (
        NZModuleBinding(
            module_id="acc_earners_levy",
            rulespec_path="nz/regulations/acc/earners_levy.yaml",
            entity="person",
            default_outputs=(
                ACC_EARNERS_LEVY_INCLUDING_GST,
                ACC_EARNERS_LEVY_EXCLUDING_GST,
            ),
            description="ACC Earners' Levy Regulations 2025 standard levy.",
        ),
        NZModuleBinding(
            module_id="income_tax_schedule_1",
            rulespec_path="nz/statutes/income_tax/schedule_1/individual_income_tax.yaml",
            entity="person",
            default_outputs=(INCOME_TAX_BEFORE_CREDITS,),
            description=(
                "Income Tax Act 2007 Schedule 1 marginal tax bands "
                "(requires person.taxable_income)."
            ),
        ),
        NZModuleBinding(
            module_id="individual_credits",
            rulespec_path="nz/statutes/income_tax/credits/individual_credits.yaml",
            entity="person",
            default_outputs=("independent_earner_tax_credit",),
            description="Independent Earner Tax Credit (LC 13) and individual credits.",
        ),
        NZModuleBinding(
            module_id="main_benefits_rates",
            rulespec_path="nz/statutes/social_security/main_benefits/rates.yaml",
            entity="person",
            default_outputs=(
                "jobseeker_support_net_weekly_payment",
                "sole_parent_support_net_weekly_payment",
                "supported_living_payment_net_weekly_payment",
            ),
            description="Social Security Act 2018 Schedule 4 main benefit weekly rates.",
        ),
        NZModuleBinding(
            module_id="nz_super",
            rulespec_path="nz/statutes/new_zealand_superannuation/core.yaml",
            entity="person",
            default_outputs=(
                "entitled_to_new_zealand_superannuation",
                "nz_super_weekly_amount_before_tax",
            ),
            description="New Zealand Superannuation entitlement and before-tax weekly rate.",
        ),
        NZModuleBinding(
            module_id="winter_energy_payment",
            rulespec_path="nz/statutes/social_security/winter_energy_payment/core.yaml",
            entity="person",
            default_outputs=("winter_energy_payment_amount_per_winter_period",),
            description="Winter Energy Payment annual winter-period entitlement.",
        ),
        NZModuleBinding(
            module_id="family_tax_credits",
            rulespec_path="nz/statutes/income_tax/family_scheme/tax_credits.yaml",
            entity="family",
            # Note: best_start_tax_credit in this module is Child-scoped and
            # requires an AxiomView or family-level aggregation before wiring.
            default_outputs=(
                "family_tax_credit_after_abatement",
                "in_work_or_child_tax_credit_after_abatement",
                "minimum_family_tax_credit",
            ),
            description="Working for Families (FTC, IWTC, MFTC; Family-scoped outputs).",
        ),
        NZModuleBinding(
            module_id="accommodation_supplement",
            rulespec_path="nz/statutes/social_security/accommodation_supplement/core.yaml",
            entity="family",
            default_outputs=(
                "accommodation_supplement_rounded_weekly_payment",
                "accommodation_supplement_non_rate_entitlement_requirements",
            ),
            description="Accommodation Supplement entitlement gates and weekly payment.",
        ),
        NZModuleBinding(
            module_id="childcare_assistance",
            rulespec_path="nz/regulations/social_security/childcare_assistance/core.yaml",
            entity="person",
            default_outputs=(
                "childcare_subsidy_weekly_payment",
                "childcare_assistance_hourly_rate_after_fee_cap",
            ),
            description="MSD Childcare Subsidy (Schedule 2, Social Security Regulations 2018).",
        ),
    )
}

# Only modules whose inputs exist directly on the closed Microcosm-NZ export
# contract belong in DEFAULT_NZ_MODULES. Modules requiring caller-prepared
# inputs (such as person.taxable_income for income_tax_schedule_1) are opt-in.
DEFAULT_NZ_MODULES: tuple[str, ...] = ("acc_earners_levy",)


def nz_tax_year_bounds(tax_year_start: int) -> tuple[str, str, str]:
    """Return the inclusive dates and Axiom period kind for a tax-year start year."""
    if isinstance(tax_year_start, bool) or not isinstance(tax_year_start, int):
        raise ValueError(
            f"New Zealand tax_year_start must be an integer, got {tax_year_start!r}."
        )
    if tax_year_start < 1900 or tax_year_start > 2200:
        raise ValueError(
            f"New Zealand tax_year_start out of supported range: {tax_year_start}."
        )
    return (f"{tax_year_start}-04-01", f"{tax_year_start + 1}-03-31", "tax_year")


class AxiomNewZealand(TaxBenefitModel):
    id: str = "axiom-rulespec-nz"
    description: str = (
        "New Zealand tax and benefit rules encoded as RuleSpec "
        "(TheAxiomFoundation/rulespec-nz), executed by the Axiom rules engine "
        "over Microcosm entity tables."
    )


nz_model = AxiomNewZealand()


def _resolve_outputs(
    modules: list[str], overrides: dict[str, list[str]] | None
) -> dict[str, list[str]]:
    if not modules:
        raise ValueError("AxiomNewZealandPilot requires at least one module.")
    if len(set(modules)) != len(modules):
        raise ValueError("Duplicate New Zealand module.")
    overrides = overrides or {}
    if unknown := set(overrides) - set(modules):
        raise ValueError(
            f"output_variables references unselected modules {sorted(unknown)}."
        )

    resolved = {}
    seen = set()
    for name in modules:
        if name not in NZ_MODULE_BINDINGS:
            raise ValueError(f"Unknown New Zealand module {name!r}.")
        binding = NZ_MODULE_BINDINGS[name]
        outputs = overrides.get(name, list(binding.default_outputs))
        if not outputs:
            raise ValueError(
                f"output_variables[{name!r}] must contain at least one variable."
            )
        for variable in outputs:
            key = (binding.entity, variable)
            if key in seen:
                raise ValueError(
                    f"Duplicate output variable {variable!r} on {binding.entity}."
                )
            seen.add(key)
        resolved[name] = outputs
    return resolved


def _input_tables_sha256(tables: dict[str, pd.DataFrame]) -> str:
    """Fingerprint the effective inputs, including columns supplied after load."""
    digest = sha256()
    for name, table in sorted(tables.items()):
        schema = [(column, str(dtype)) for column, dtype in table.dtypes.items()]
        digest.update(json.dumps([name, len(table), schema]).encode())
        hashes = pd.util.hash_pandas_object(table, index=True)
        digest.update(hashes.to_numpy(dtype="<u8").tobytes())
    return digest.hexdigest()


class AxiomNewZealandPilot(TaxBenefitModelVersion):
    """Run one or more RuleSpec modules for a New Zealand tax year."""

    country_code: ClassVar[str] = "nz"

    rulespec_root: str
    period: Optional[int] = None
    modules: list[str]
    output_variables: dict[str, list[str]]
    runtime_provenance: dict[str, Any]

    def __init__(self, **kwargs: Any) -> None:
        root = Path(kwargs["rulespec_root"]).expanduser().resolve()
        if kwargs.get("period") is not None:
            nz_tax_year_bounds(kwargs["period"])
        modules = list(kwargs.get("modules", DEFAULT_NZ_MODULES))
        outputs = _resolve_outputs(modules, kwargs.get("output_variables"))
        provenance = _build_runtime_provenance(root, modules)
        version = _provenance_version(provenance)
        kwargs.update(
            rulespec_root=str(root),
            modules=modules,
            output_variables=outputs,
            runtime_provenance=provenance,
            model=nz_model,
            version=version,
            id=f"{nz_model.id}@{version}",
        )
        super().__init__(**kwargs)

    def _matches_cached_output(
        self, simulation: "Simulation", cached: "Simulation"
    ) -> bool:
        return False

    def _should_cache_output(self) -> bool:
        return False

    def run(self, simulation: "Simulation") -> "Simulation":
        root = Path(self.rulespec_root)
        if _build_runtime_provenance(root, self.modules) != self.runtime_provenance:
            raise RuntimeError(
                "The RuleSpec/Axiom runtime changed after model construction. "
                "Construct a new AxiomNewZealandPilot to use the current runtime."
            )
        for control in ("policy", "dynamic", "scoping_strategy"):
            if getattr(simulation, control) is not None:
                raise NotImplementedError(
                    f"AxiomNewZealandPilot does not support Simulation.{control}."
                )
        if simulation.extra_variables:
            raise NotImplementedError(
                "AxiomNewZealandPilot does not support Simulation.extra_variables. "
                "Pass output_variables to the model instead."
            )

        dataset = simulation.dataset
        if not isinstance(dataset, MicrocosmNewZealandDataset):
            raise TypeError(
                "AxiomNewZealandPilot requires a MicrocosmNewZealandDataset."
            )
        if dataset.is_output_dataset:
            raise ValueError(
                "AxiomNewZealandPilot cannot run over a derived output dataset."
            )
        if dataset.data is None:
            dataset.load()
        assert dataset.data is not None
        tables = _weighted_tables(
            pd.DataFrame(dataset.data.person),
            pd.DataFrame(dataset.data.family),
            pd.DataFrame(dataset.data.household),
        )
        inputs = {
            "source_file_sha256": dataset.source_file_sha256,
            "input_tables_sha256": _input_tables_sha256(tables),
        }
        policy_period = self.period if self.period is not None else dataset.year
        start, end, kind = nz_tax_year_bounds(policy_period)
        bounds = {"start": start, "end": end, "kind": kind}
        Frame, WeightKind, Weights, NZ_SCHEMA, NZ_NESTING, AxiomEngine, AxiomPeriod = (
            _load_axiom_runtime()
        )
        weights = Weights(
            values=tables["household"]["household_weight"].to_numpy(),
            kind=WeightKind.CALIBRATED,
        )
        frame = Frame(
            {
                name: table.drop(columns=[f"{name}_weight"])
                for name, table in tables.items()
            },
            NZ_SCHEMA,
            {"household": weights},
        )
        for entity in ("person", "family"):
            expected = tables[entity][f"{entity}_weight"].to_numpy()
            if not np.array_equal(frame.resolve_weights(entity).values, expected):
                raise ValueError(
                    f"Frame.resolve_weights({entity!r}) disagreed with exact "
                    "household weight lookup."
                )

        for module in self.modules:
            binding = NZ_MODULE_BINDINGS[module]
            engine = AxiomEngine(
                root / binding.rulespec_path,
                schema=NZ_SCHEMA,
                rulespec_roots=(root,),
                periods={policy_period: AxiomPeriod(**bounds)},
                nesting=NZ_NESTING,
            )
            requested = self.output_variables[module]
            outputs = engine.materialize(frame, requested, policy_period)
            target = tables[binding.entity]
            for name in requested:
                values = outputs[name]
                if len(values) != len(target):
                    raise ValueError(
                        f"{module} output {name!r} has length {len(values)}, "
                        f"expected {len(target)} for {binding.entity}."
                    )
                if any(name in t for e, t in tables.items() if e != binding.entity):
                    raise ValueError(
                        f"Output {name!r} collides with another entity's column."
                    )
            tables[binding.entity] = target.assign(
                **{name: outputs[name] for name in requested}
            )

        metadata = deepcopy(dataset.metadata)
        runs = metadata.setdefault("policyengine_axiom_runs", [])
        if not isinstance(runs, list):
            raise ValueError(
                "New Zealand metadata field 'policyengine_axiom_runs' must be a list."
            )
        runs.append(
            {
                "dataset_year": dataset.year,
                "policy_period": policy_period,
                "tax_year_bounds": bounds,
                "model_version": self.version,
                "inputs": inputs,
                "configuration": {
                    "modules": list(self.modules),
                    "output_variables": deepcopy(self.output_variables),
                },
                "provenance": deepcopy(self.runtime_provenance),
            }
        )
        simulation.output_dataset = MicrocosmNewZealandDataset(
            id=simulation.id,
            name=dataset.name,
            description=dataset.description,
            year=dataset.year,
            policy_period=policy_period,
            is_output_dataset=True,
            source_file_sha256=dataset.source_file_sha256,
            metadata=metadata,
            data=NZYearData.from_tables(tables),
        )
        return simulation

    def save(self, simulation: "Simulation") -> None:
        """Pilot runs are recomputed on demand."""

    def load(self, simulation: "Simulation") -> None:
        raise FileNotFoundError("Pilot runs are recomputed on demand.")


def _load_axiom_runtime() -> tuple[Any, Any, Any, Any, Any, Any, Any]:
    """Load the source-only Microcosm/Axiom runtime at the execution boundary."""
    try:
        from microcosm.frame import Frame, WeightKind, Weights
        from microcosm.frame.adapters.axiom import (
            NZ_NESTING,
            NZ_SCHEMA,
            AxiomEngine,
            AxiomPeriod,
        )
    except ImportError as error:
        raise ImportError(
            "The New Zealand pilot needs microcosm-frame "
            "(PolicyEngine/microcosm, packages/microcosm-frame) and "
            "axiom-rules-engine (TheAxiomFoundation/axiom-rules-engine) "
            "with its dense extension; install compatible source checkouts."
        ) from error
    return Frame, WeightKind, Weights, NZ_SCHEMA, NZ_NESTING, AxiomEngine, AxiomPeriod


def _sha256_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _tree_sha256(files: list[tuple[str, Path]]) -> str:
    """Bind relative paths and contents with length-prefixed byte strings."""
    digest = sha256()
    for relative, path in files:
        for payload in (relative.encode(), path.read_bytes()):
            digest.update(len(payload).to_bytes(8, "big"))
            digest.update(payload)
    return digest.hexdigest()


def _rulespec_tree_sha256(root: Path) -> str:
    files = [
        (path.relative_to(root).as_posix(), path)
        for path in sorted((root / "nz").rglob("*"))
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
    ]
    if not files:
        raise FileNotFoundError(
            f"No New Zealand RuleSpec YAML files below {root / 'nz'}."
        )
    return _tree_sha256(files)


def _runtime_spec(name: str) -> Any:
    try:
        spec = find_spec(name)
    except ImportError as error:
        raise ImportError(f"The New Zealand pilot cannot locate {name!r}.") from error
    if spec is None:
        raise ImportError(f"The New Zealand pilot cannot locate {name!r}.")
    return spec


def _module_sha256(name: str) -> str:
    origin = _runtime_spec(name).origin
    if not origin or not Path(origin).is_file():
        raise ImportError(f"Runtime module {name!r} has no hashable file.")
    return _sha256_file(Path(origin))


def _package_tree_sha256(name: str, *, native: bool = False) -> str:
    """Include the compiled dense engine along with any Python package shim."""
    spec = _runtime_spec(name)
    locations = spec.submodule_search_locations
    if not locations:
        if (
            native
            and spec.origin
            and Path(spec.origin).suffix.lower() in _NATIVE_EXTENSION_SUFFIXES
        ):
            return _sha256_file(Path(spec.origin))
        raise ImportError(
            f"Runtime package {name!r} has no hashable package or binary."
        )

    suffixes = {".py"}
    if native:
        suffixes.update(_NATIVE_EXTENSION_SUFFIXES)
    roots = sorted(Path(location).resolve() for location in locations)
    files = [
        (f"{index}/{path.relative_to(root).as_posix()}", path)
        for index, root in enumerate(roots)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix.lower() in suffixes
    ]
    if native and not any(
        path.suffix.lower() in _NATIVE_EXTENSION_SUFFIXES for _, path in files
    ):
        raise ImportError(f"Native package {name!r} has no compiled extension binary.")
    if not files:
        raise ImportError(f"Runtime package {name!r} has no Python source files.")
    return _tree_sha256(files)


def _distribution_version(name: str) -> Optional[str]:
    try:
        return importlib_metadata.version(name)
    except importlib_metadata.PackageNotFoundError:
        return None


def _build_runtime_provenance(
    rulespec_root: Path,
    modules: list[str],
) -> dict[str, Any]:
    """Bind exact rulespec-nz modules, tree, adapter, wrapper, and native engine bytes."""
    module_digests: dict[str, dict[str, str]] = {}
    for module_id in modules:
        binding = NZ_MODULE_BINDINGS[module_id]
        module_path = rulespec_root / binding.rulespec_path
        if not module_path.is_file():
            raise FileNotFoundError(
                f"rulespec-nz module {module_id!r} not found at {module_path}; "
                "pass a checkout of TheAxiomFoundation/rulespec-nz as rulespec_root."
            )
        module_digests[module_id] = {
            "path": binding.rulespec_path,
            "sha256": _sha256_file(module_path),
        }

    return {
        "rulespec": {
            "repository": "TheAxiomFoundation/rulespec-nz",
            "modules": module_digests,
            "new_zealand_tree_sha256": _rulespec_tree_sha256(rulespec_root),
        },
        "runtime": {
            "microcosm_frame_version": _distribution_version("microcosm-frame"),
            "microcosm_frame_tree_sha256": _package_tree_sha256("microcosm.frame"),
            "microcosm_axiom_adapter_sha256": _module_sha256(
                "microcosm.frame.adapters.axiom"
            ),
            "axiom_python_version": _distribution_version("axiom-rules-engine"),
            "axiom_python_sha256": _module_sha256("axiom_rules_engine.dense"),
            "axiom_dense_version": _distribution_version("axiom-rules-engine-dense"),
            "axiom_dense_sha256": _package_tree_sha256(
                "axiom_rules_engine_dense", native=True
            ),
        },
    }


def _provenance_version(provenance: dict[str, Any]) -> str:
    rulespec_sha = provenance["rulespec"]["new_zealand_tree_sha256"]
    canonical = json.dumps(
        provenance,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    runtime_sha = sha256(canonical).hexdigest()
    return f"rulespec-nz@{rulespec_sha[:12]}+runtime@{runtime_sha[:12]}"
