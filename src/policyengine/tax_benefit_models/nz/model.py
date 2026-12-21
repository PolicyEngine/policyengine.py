"""Axiom-backed New Zealand pilot model version.

New Zealand runs on the Axiom rules engine: statutes and regulations encoded
as RuleSpec YAML in ``TheAxiomFoundation/rulespec-nz``, compiled and executed
by ``axiom-rules-engine``, and driven over Microcosm-NZ 3-entity tables
(``person``, ``family``, ``household``) through the ``microcosm.frame`` Axiom
adapter (``NZ_SCHEMA`` + ``NZ_NESTING``) with explicit New Zealand tax-year
period bounds (1 April to 31 March, ``period_kind="tax_year"``).

Like ``tax_benefit_models.be``, this integration is opt-in and stays outside
the managed US/UK release machinery until New Zealand has a jointly versioned
certified release bundle.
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
from microdf import MicroDataFrame
from pydantic import BaseModel, ConfigDict, Field, model_validator

from policyengine.core import TaxBenefitModel, TaxBenefitModelVersion

from .datasets import (
    MicrocosmNewZealandDataset,
    NZYearData,
    _entities_with_household_weights,
    _serialize_microdataframe,
)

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
    """Return explicit ``(start, end, period_kind)`` bounds for a NZ tax year.

    Matches Microcosm's NZ export contract (``_period.dataset_time_period``),
    which identifies each 1 April to 31 March tax year by its starting calendar
    year (for example, ``2026`` -> ``2026-04-01`` through ``2027-03-31``,
    ``period_kind="tax_year"`` for TY2026-27).
    """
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


def _validate_modules_and_outputs(
    modules: list[str],
    output_variables: Optional[dict[str, list[str]]],
) -> tuple[list[str], dict[str, list[str]]]:
    if not modules:
        raise ValueError("AxiomNewZealandPilot requires at least one module.")
    seen: set[str] = set()
    validated_modules: list[str] = []
    for module_id in modules:
        if module_id not in NZ_MODULE_BINDINGS:
            raise ValueError(
                f"Unknown New Zealand module {module_id!r}; supported modules: "
                f"{sorted(NZ_MODULE_BINDINGS)}."
            )
        if module_id in seen:
            raise ValueError(
                f"Duplicate New Zealand module {module_id!r} in modules list."
            )
        seen.add(module_id)
        validated_modules.append(module_id)

    resolved_outputs: dict[str, list[str]] = {}
    if output_variables is not None:
        unknown_keys = set(output_variables) - seen
        if unknown_keys:
            raise ValueError(
                "output_variables references module(s) not in modules: "
                f"{sorted(unknown_keys)}."
            )
    for module_id in validated_modules:
        binding = NZ_MODULE_BINDINGS[module_id]
        if output_variables is not None and module_id in output_variables:
            vars_for_module = list(output_variables[module_id])
            if not vars_for_module:
                raise ValueError(
                    f"output_variables[{module_id!r}] must contain at least one variable."
                )
        else:
            vars_for_module = list(binding.default_outputs)
        resolved_outputs[module_id] = vars_for_module

    # Reject duplicate output column names on the same entity before execution.
    outputs_by_entity: dict[str, dict[str, str]] = {}
    for module_id in validated_modules:
        entity = NZ_MODULE_BINDINGS[module_id].entity
        entity_map = outputs_by_entity.setdefault(entity, {})
        for var in resolved_outputs[module_id]:
            if var in entity_map:
                raise ValueError(
                    f"Duplicate New Zealand output variable {var!r} on entity "
                    f"{entity!r} (from modules {entity_map[var]!r} and {module_id!r})."
                )
            entity_map[var] = module_id

    return validated_modules, resolved_outputs


def _input_tables_sha256(
    person: pd.DataFrame,
    family: pd.DataFrame,
    household: pd.DataFrame,
) -> str:
    """Hash effective in-memory input tables deterministically for run provenance."""
    payload = {
        "person": _serialize_microdataframe(MicroDataFrame(person)).model_dump(
            mode="json"
        ),
        "family": _serialize_microdataframe(MicroDataFrame(family)).model_dump(
            mode="json"
        ),
        "household": _serialize_microdataframe(MicroDataFrame(household)).model_dump(
            mode="json"
        ),
    }
    canonical = json.dumps(
        payload,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return sha256(canonical).hexdigest()


class AxiomNewZealandPilot(TaxBenefitModelVersion):
    """Multi-module Axiom New Zealand model version over Microcosm-NZ tables."""

    country_code: ClassVar[str] = "nz"
    _serialize_subclass_fields: ClassVar[bool] = True

    rulespec_root: str
    period: Optional[int] = None
    modules: list[str] = Field(default_factory=lambda: list(DEFAULT_NZ_MODULES))
    output_variables: Optional[dict[str, list[str]]] = None
    runtime_provenance: dict[str, Any]

    @model_validator(mode="before")
    @classmethod
    def _populate_content_identity(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        data = dict(values)
        if "rulespec_root" not in data:
            return data
        rulespec_root = Path(data["rulespec_root"]).expanduser().resolve()
        if data.get("period") is not None:
            nz_tax_year_bounds(data["period"])
        raw_modules = list(data.get("modules", DEFAULT_NZ_MODULES))
        raw_outputs = data.get("output_variables")
        validated_modules, resolved_outputs = _validate_modules_and_outputs(
            raw_modules, raw_outputs
        )
        data["rulespec_root"] = str(rulespec_root)
        data["modules"] = validated_modules
        data["output_variables"] = resolved_outputs
        data["model"] = nz_model

        # Preserve pinned runtime_provenance/version/id when deserializing from JSON
        # so runtime drift is still detected at execution time. Never silently
        # overwrite a pinned version/id if runtime_provenance was stripped.
        if data.get("runtime_provenance") is not None:
            expected_version = _provenance_version(data["runtime_provenance"])
            expected_id = f"{nz_model.id}@{expected_version}"
            if "version" in data and data["version"] != expected_version:
                raise ValueError(
                    "Serialized AxiomNewZealandPilot version does not match its "
                    "runtime_provenance."
                )
            if "id" in data and data["id"] != expected_id:
                raise ValueError(
                    "Serialized AxiomNewZealandPilot id does not match its "
                    "runtime_provenance."
                )
            data["version"] = expected_version
            data["id"] = expected_id
        else:
            if data.get("version") is not None or data.get("id") is not None:
                raise ValueError(
                    "Incomplete pinned AxiomNewZealandPilot identity: version/id "
                    "was supplied without runtime_provenance."
                )
            runtime_provenance = _build_runtime_provenance(
                rulespec_root, validated_modules
            )
            version = _provenance_version(runtime_provenance)
            data["runtime_provenance"] = runtime_provenance
            data["version"] = version
            data["id"] = f"{nz_model.id}@{version}"
        return data

    def _assert_runtime_provenance_unchanged(self) -> None:
        current_provenance = _build_runtime_provenance(
            Path(self.rulespec_root), self.modules
        )
        if current_provenance != self.runtime_provenance:
            raise RuntimeError(
                "The RuleSpec/Axiom runtime changed after this New Zealand "
                "model version was constructed; construct a new "
                "AxiomNewZealandPilot so its content identity matches the code "
                "that will execute."
            )

    def _validate_cached_output(self) -> None:
        self._assert_runtime_provenance_unchanged()

    def _matches_cached_output(
        self, simulation: "Simulation", cached: "Simulation"
    ) -> bool:
        """Pilot simulations are always recomputed rather than served from cache."""
        return False

    def _should_cache_output(self) -> bool:
        """Do not insert pilot snapshots into the shared in-memory Simulation cache."""
        return False

    def run(self, simulation: "Simulation") -> "Simulation":
        self._assert_runtime_provenance_unchanged()

        # Fail closed on simulation controls this pilot does not implement.
        if simulation.policy is not None:
            raise NotImplementedError(
                "AxiomNewZealandPilot does not support Simulation.policy "
                "reforms; run against a reform rulespec-nz checkout instead."
            )
        if simulation.dynamic is not None:
            raise NotImplementedError(
                "AxiomNewZealandPilot does not support Simulation.dynamic "
                "behavioural overlays."
            )
        if simulation.scoping_strategy is not None:
            raise NotImplementedError(
                "AxiomNewZealandPilot does not support Simulation.scoping_strategy."
            )
        if simulation.extra_variables:
            raise NotImplementedError(
                "AxiomNewZealandPilot does not support Simulation.extra_variables; "
                "pass output_variables to AxiomNewZealandPilot instead."
            )

        Frame, WeightKind, Weights, NZ_SCHEMA, NZ_NESTING, AxiomEngine, AxiomPeriod = (
            _load_axiom_runtime()
        )

        dataset = simulation.dataset
        if not isinstance(dataset, MicrocosmNewZealandDataset):
            raise TypeError(
                "AxiomNewZealandPilot requires a MicrocosmNewZealandDataset, "
                f"got {type(dataset).__name__}."
            )
        if dataset.is_output_dataset:
            raise ValueError(
                "AxiomNewZealandPilot cannot run over a derived output dataset; "
                "pass the input MicrocosmNewZealandDataset instead so outputs "
                "from different policy periods are never mixed."
            )
        if dataset.data is None:
            dataset.load()
        # Re-check after lazy load() restores policyengine_is_output_dataset from HDF5.
        if dataset.is_output_dataset:
            raise ValueError(
                "AxiomNewZealandPilot cannot run over a derived output dataset; "
                "pass the input MicrocosmNewZealandDataset instead so outputs "
                "from different policy periods are never mixed."
            )
        assert dataset.data is not None

        person, family, household = _entities_with_household_weights(
            pd.DataFrame(dataset.data.person),
            pd.DataFrame(dataset.data.family),
            pd.DataFrame(dataset.data.household),
        )

        # Use the source digest captured when the artifact was loaded (never
        # re-hashing a file on disk that may have been replaced after load).
        source_file_sha256 = dataset.source_file_sha256
        input_tables_sha256 = _input_tables_sha256(person, family, household)

        policy_period = self.period if self.period is not None else dataset.year
        start_date, end_date, period_kind = nz_tax_year_bounds(policy_period)
        axiom_period = AxiomPeriod(start=start_date, end=end_date, kind=period_kind)

        weights = {
            "household": Weights(
                values=household["household_weight"].to_numpy(),
                kind=WeightKind.CALIBRATED,
            )
        }
        frame = Frame(
            {
                "person": person.drop(columns=["person_weight"]),
                "family": family.drop(columns=["family_weight"]),
                "household": household.drop(columns=["household_weight"]),
            },
            NZ_SCHEMA,
            weights,
        )
        # Resolve effective family and person weights through Microcosm's Frame contract
        # and verify exact agreement with lossless ID lookup (catching mixed signed/
        # unsigned or >2**53 integer ID precision loss).
        resolved_family_weights = np.asarray(
            frame.resolve_weights("family").values, dtype=float
        )
        resolved_person_weights = np.asarray(
            frame.resolve_weights("person").values, dtype=float
        )
        if not np.array_equal(
            resolved_family_weights, family["family_weight"].to_numpy(dtype=float)
        ) or not np.array_equal(
            resolved_person_weights, person["person_weight"].to_numpy(dtype=float)
        ):
            raise ValueError(
                "Frame.resolve_weights() disagreed with exact household weight "
                "mapping (check for mixed signed/unsigned or >2**53 integer IDs)."
            )
        family = family.assign(family_weight=resolved_family_weights.copy())
        person = person.assign(person_weight=resolved_person_weights.copy())

        entity_tables: dict[str, pd.DataFrame] = {
            "person": person,
            "family": family,
            "household": household,
        }

        rulespec_root = Path(self.rulespec_root)
        assert self.output_variables is not None
        for module_id in self.modules:
            binding = NZ_MODULE_BINDINGS[module_id]
            module_path = rulespec_root / binding.rulespec_path
            if not module_path.is_file():
                raise FileNotFoundError(
                    f"rulespec-nz module {module_id!r} not found at {module_path}; "
                    "pass a checkout of TheAxiomFoundation/rulespec-nz as rulespec_root."
                )
            engine = AxiomEngine(
                module_path,
                schema=NZ_SCHEMA,
                rulespec_roots=(rulespec_root,),
                periods={policy_period: axiom_period},
                nesting=NZ_NESTING,
            )
            requested = self.output_variables[module_id]
            outputs = engine.materialize(frame, requested, policy_period)
            target_table = entity_tables[binding.entity]
            for name, values in outputs.items():
                if len(values) != len(target_table):
                    raise ValueError(
                        f"New Zealand module {module_id!r} output {name!r} has "
                        f"length {len(values)}, expected {len(target_table)} for "
                        f"entity {binding.entity!r}."
                    )
                for other_entity, other_table in entity_tables.items():
                    if other_entity != binding.entity and name in other_table.columns:
                        raise ValueError(
                            f"New Zealand module {module_id!r} output {name!r} on "
                            f"entity {binding.entity!r} collides with existing "
                            f"column on entity {other_entity!r}."
                        )
                entity_tables[binding.entity] = target_table.assign(**{name: values})
                target_table = entity_tables[binding.entity]

        person = entity_tables["person"]
        family = entity_tables["family"]
        household = entity_tables["household"]

        output_metadata = deepcopy(dataset.metadata)
        prior_runs = output_metadata.get("policyengine_axiom_runs", [])
        if not isinstance(prior_runs, list):
            raise ValueError(
                "New Zealand dataset metadata field 'policyengine_axiom_runs' "
                "must be a list when present."
            )
        output_metadata["policyengine_axiom_runs"] = [
            *deepcopy(prior_runs),
            {
                "dataset_year": dataset.year,
                "policy_period": policy_period,
                "tax_year_bounds": {
                    "start": start_date,
                    "end": end_date,
                    "kind": period_kind,
                },
                "model_version": self.version,
                "inputs": {
                    "source_file_sha256": source_file_sha256,
                    "input_tables_sha256": input_tables_sha256,
                },
                "configuration": {
                    "modules": list(self.modules),
                    "output_variables": deepcopy(self.output_variables),
                },
                "provenance": deepcopy(self.runtime_provenance),
            },
        ]

        simulation.output_dataset = MicrocosmNewZealandDataset(
            id=simulation.id,
            name=dataset.name,
            description=dataset.description,
            filepath=None,
            year=dataset.year,
            policy_period=policy_period,
            is_output_dataset=True,
            source_file_sha256=source_file_sha256,
            metadata=output_metadata,
            data=NZYearData(
                person=MicroDataFrame(person, weights="person_weight"),
                family=MicroDataFrame(family, weights="family_weight"),
                household=MicroDataFrame(household, weights="household_weight"),
            ),
        )
        return simulation

    def save(self, simulation: "Simulation") -> None:
        """Pilot simulations are recomputed, not persisted."""

    def load(self, simulation: "Simulation") -> None:
        raise FileNotFoundError("Pilot simulations are recomputed, not persisted.")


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


def _rulespec_tree_sha256(root: Path) -> str:
    """Hash every New Zealand RuleSpec YAML path and byte payload deterministically."""
    country_root = root / "nz"
    files = sorted(
        path
        for path in country_root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
    )
    if not files:
        raise FileNotFoundError(
            f"No New Zealand RuleSpec YAML files found below {country_root}."
        )
    digest = sha256()
    for path in files:
        relative = path.relative_to(root).as_posix().encode("utf-8")
        payload = path.read_bytes()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _module_sha256(module_name: str) -> str:
    try:
        spec = find_spec(module_name)
    except (ImportError, ModuleNotFoundError) as error:
        raise ImportError(
            f"The New Zealand pilot cannot locate runtime module {module_name!r}."
        ) from error
    if spec is None or not spec.origin:
        raise ImportError(
            f"The New Zealand pilot cannot locate runtime module {module_name!r}."
        )
    path = Path(spec.origin)
    if not path.is_file():
        raise ImportError(
            f"Runtime module {module_name!r} has no hashable file at {path}."
        )
    return _sha256_file(path)


def _native_extension_sha256(module_name: str) -> str:
    """Hash the compiled native extension binary in both wheel/package and
    single-file extension layouts (never hashing only a maturin ``__init__.py`` shim).
    """
    try:
        spec = find_spec(module_name)
    except (ImportError, ModuleNotFoundError) as error:
        raise ImportError(
            f"The New Zealand pilot cannot locate native module {module_name!r}."
        ) from error
    if spec is None:
        raise ImportError(
            f"The New Zealand pilot cannot locate native module {module_name!r}."
        )

    locations = getattr(spec, "submodule_search_locations", None)
    if locations:
        roots = sorted(Path(location).resolve() for location in locations)
        files = [
            (root_index, root, path)
            for root_index, root in enumerate(roots)
            for path in sorted(root.rglob("*"))
            if path.is_file()
            and path.suffix.lower() in ({".py"} | _NATIVE_EXTENSION_SUFFIXES)
        ]
        binaries = [
            path
            for _, _, path in files
            if path.suffix.lower() in _NATIVE_EXTENSION_SUFFIXES
        ]
        if not binaries:
            raise ImportError(
                f"Native package {module_name!r} has no compiled extension binary "
                f"under {[str(r) for r in roots]}."
            )
        digest = sha256()
        for root_index, root, path in files:
            relative = f"{root_index}/{path.relative_to(root).as_posix()}".encode()
            payload = path.read_bytes()
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            digest.update(len(payload).to_bytes(8, "big"))
            digest.update(payload)
        return digest.hexdigest()

    if not spec.origin:
        raise ImportError(
            f"Native module {module_name!r} has no hashable binary origin."
        )
    origin_path = Path(spec.origin)
    if not origin_path.is_file():
        raise ImportError(
            f"Native module {module_name!r} has no hashable file at {origin_path}."
        )
    if origin_path.suffix.lower() not in _NATIVE_EXTENSION_SUFFIXES:
        raise ImportError(
            f"Native module {module_name!r} resolved to non-binary file {origin_path}; "
            "refusing to hash only a Python shim."
        )
    return _sha256_file(origin_path)


def _package_tree_sha256(package_name: str) -> str:
    try:
        spec = find_spec(package_name)
    except (ImportError, ModuleNotFoundError) as error:
        raise ImportError(
            f"The New Zealand pilot cannot locate runtime package {package_name!r}."
        ) from error
    locations = None if spec is None else spec.submodule_search_locations
    if not locations:
        raise ImportError(
            f"Runtime package {package_name!r} has no hashable source tree."
        )
    roots = sorted(Path(location).resolve() for location in locations)
    files = [
        (root_index, root, path)
        for root_index, root in enumerate(roots)
        for path in sorted(root.rglob("*.py"))
        if path.is_file()
    ]
    if not files:
        raise ImportError(
            f"Runtime package {package_name!r} has no Python source files."
        )
    digest = sha256()
    for root_index, root, path in files:
        relative = f"{root_index}/{path.relative_to(root).as_posix()}".encode()
        payload = path.read_bytes()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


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
            "axiom_dense_sha256": _native_extension_sha256("axiom_rules_engine_dense"),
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
