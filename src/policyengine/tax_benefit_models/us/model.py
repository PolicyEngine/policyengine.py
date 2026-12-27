import datetime
import hashlib
import json
from contextvars import ContextVar
from copy import deepcopy
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, ClassVar, Optional

import pandas as pd
from microdf import MicroDataFrame

from policyengine.core import TaxBenefitModel
from policyengine.core.scoping_strategy import RowFilterStrategy
from policyengine.provenance.dataset_materialization import (
    ANNUAL_SOURCE_CACHE_DIR,
    DEFAULT_DATA_DIR,
    materialize_dataset,
)
from policyengine.provenance.manifest import _dataset_years, get_release_manifest
from policyengine.tax_benefit_models.common import MicrosimulationModelVersion
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)
from policyengine.tax_benefit_models.common.model_version import (
    output_dataset_filepath as _output_dataset_filepath,
)
from policyengine.utils.entity_utils import filter_dataset_by_household_ids
from policyengine.utils.hashing import sha256_file

from .datasets import (
    US_ENTITY_ID_COLUMNS,
    US_PERSON_ENTITY_ID_COLUMNS,
    PolicyEngineUSDataset,
    USYearData,
    _annual_dataset,
    _annual_history_problem,
    _annual_input_sources,
    _require_annual_pin,
    _require_self_contained_hdf5,
    _validate_annual_file_year,
    _validate_annual_materialization,
    _validate_annual_tables,
    _validate_entity_ids,
)
from .legacy_inputs import (
    RENAMES_RECORD_KEY,
    _record_input_variables,
    apply_legacy_input_renames,
    apply_legacy_input_renames_to_microsimulation,
    pending_legacy_input_renames,
)
from .legacy_spm import (
    RECORD_KEY as LEGACY_SPM_RECORD_KEY,
)
from .legacy_spm import (
    derive_from_stored_tables,
    expected_profile_for_dataset,
    legacy_spm_for_run,
    legacy_spm_source,
    prepare_microsimulation,
    set_declarations,
)
from .legacy_spm.independence import INDEPENDENCE_ROLE
from .legacy_spm.model_adapter import UNIVERSE_VARIABLE
from .legacy_spm.universe import person_link
from .spm import (
    SPMProvenance,
    SPMSelection,
    calculation_provenance,
    resolve_spm_selection,
)

if TYPE_CHECKING:
    from policyengine.core.simulation import Simulation

US_GROUP_ENTITIES = [
    "household",
    "tax_unit",
    "spm_unit",
    "family",
    "marital_unit",
]

_POPULATION_ID_COLUMNS = frozenset(US_ENTITY_ID_COLUMNS.values()) | frozenset(
    US_PERSON_ENTITY_ID_COLUMNS.values()
)


def _hash_input_table(digest, entity, frame):
    schema = [(str(name), str(dtype)) for name, dtype in frame.dtypes.items()]
    digest.update(json.dumps([entity, len(frame), schema]).encode())
    if len(frame.columns):
        hashes = pd.util.hash_pandas_object(frame, index=False)
        digest.update(hashes.to_numpy(dtype="<u8", copy=False).tobytes())


class PolicyEngineUS(TaxBenefitModel):
    id: str = "policyengine-us"
    description: str = "The US's open-source dynamic tax and benefit microsimulation model maintained by PolicyEngine."


us_model = PolicyEngineUS()


class PolicyEngineUSLatest(MicrosimulationModelVersion):
    """US runtime metadata with certification deferred until selected.

    ``data_certification`` starts unset. Managed operations validate the current
    runtime before exposing bundle provenance or using bundled data.
    """

    country_code = "us"
    package_name = "policyengine-us"
    group_entities = US_GROUP_ENTITIES
    defer_data_certification: ClassVar[bool] = True

    model: TaxBenefitModel = us_model
    version: str = None
    created_at: datetime.datetime = None

    entity_variables: dict[str, list[str]] = {
        "person": [
            # IDs and weights
            "person_id",
            "marital_unit_id",
            "family_id",
            "spm_unit_id",
            "tax_unit_id",
            "household_id",
            "person_weight",
            # Demographics
            "age",
            "is_male",
            "race",
            "is_child",
            "is_adult",
            # Income
            "employment_income",
            # Benefits
            "ssi",
            "social_security",
            "medicare_cost",
            "medicaid",
            "unemployment_compensation",
        ],
        "marital_unit": [
            "marital_unit_id",
            "marital_unit_weight",
        ],
        "family": [
            "family_id",
            "family_weight",
        ],
        "spm_unit": [
            "spm_unit_id",
            "spm_unit_weight",
            "snap",
            "tanf",
            "spm_unit_net_income",
            # Poverty measures
            "spm_unit_is_in_spm_poverty",
            "spm_unit_is_in_deep_spm_poverty",
        ],
        "tax_unit": [
            "tax_unit_id",
            "tax_unit_weight",
            "income_tax",
            "employee_payroll_tax",
            "state_income_tax",
            "household_state_income_tax",
            "eitc",
            "ctc",
        ],
        "household": [
            "household_id",
            "household_weight",
            "household_count_people",
            "household_net_income",
            "household_income_decile",
            "household_benefits",
            "household_tax",
            "household_market_income",
            "congressional_district_geoid",
        ],
    }

    @property
    def trace_tro(self) -> dict:
        """Export bundle provenance only after current runtime certification."""
        self.require_data_certification()
        return super().trace_tro

    # --- Hooks -----------------------------------------------------------
    @classmethod
    def _get_runtime_data_build_metadata(cls) -> dict[str, Optional[str]]:
        try:
            from policyengine_us.build_metadata import get_data_build_metadata
        except ModuleNotFoundError as exc:
            if exc.name != "policyengine_us.build_metadata":
                raise
            return {}
        return get_data_build_metadata() or {}

    def _load_system(self):
        from policyengine.provenance.loaded import record_loaded_versions

        record_loaded_versions(("spm-calculator",))
        from policyengine_us.system import system

        return system

    def _load_region_registry(self):
        from policyengine.countries.us.regions import us_region_registry

        return us_region_registry

    @property
    def _dataset_class(self):
        return PolicyEngineUSDataset

    @property
    def release_bundle(self):
        certification = self.require_data_certification()
        bundle = super().release_bundle
        bundle["model_version"] = certification.certified_for_model_version
        return bundle

    def _validate_cached_output(self) -> None:
        self.require_data_certification()

    def _scoped_input_tables(self, simulation: "Simulation") -> dict:
        from spm_calculator.policyengine_adapter import validate_policyengine_inputs

        dataset = simulation.dataset
        if dataset.data is None:
            dataset.load()
        tables = dataset.data.entity_data
        validate_policyengine_inputs(tables)
        if simulation.scoping_strategy is None:
            return tables
        return simulation.scoping_strategy.apply(
            entity_data=tables, group_entities=US_GROUP_ENTITIES, year=dataset.year
        )

    def _output_cache_identity(
        self,
        simulation: "Simulation",
        recorded: Optional[dict] = None,
        *,
        scoped_tables: Optional[dict] = None,
        input_variables: Optional[set[str]] = None,
        runtime_packages: Optional[dict[str, str]] = None,
    ) -> dict:
        """Bind an output to the resolved request, consumed inputs and runtime."""
        from policyengine.utils.parametric_reforms import build_reform_dict

        dataset = simulation.dataset
        if scoped_tables is None:
            scoped_tables = self._scoped_input_tables(simulation)

        # Keep the structural reforms' variable changes with the output so a
        # cache lookup can recognise their inputs without building a country sim.
        base_variables = self.variables_by_name.keys()
        if input_variables is not None:
            added = sorted(input_variables - base_variables)
            removed = sorted(base_variables - input_variables)
        else:
            variable_changes = (
                recorded.get("variable_changes", {})
                if isinstance(recorded, dict)
                else {}
            )
            added = variable_changes.get("added", [])
            removed = variable_changes.get("removed", [])
            input_variables = (base_variables | set(added)) - set(removed)

        scope = simulation.scoping_strategy
        legacy_profile = expected_profile_for_dataset(dataset)
        stored_legacy = dataset.metadata.get(LEGACY_SPM_RECORD_KEY)
        reforms = []
        for reform in (simulation.policy, simulation.dynamic):
            changes = build_reform_dict(reform) or {}
            # Core uses period order to break ties with the same start date.
            reforms.append(
                {name: list(periods.items()) for name, periods in changes.items()}
            )
        digest = hashlib.sha256()
        digest.update(
            json.dumps(
                [
                    dataset.year,
                    reforms,
                    scope.model_dump(mode="json") if scope is not None else None,
                    list(self.resolve_entity_variables(simulation).items()),
                    dataset.metadata.get(RENAMES_RECORD_KEY),
                    stored_legacy,
                    legacy_profile.model_dump(mode="json") if legacy_profile else None,
                ],
                sort_keys=True,
            ).encode()
        )

        # Legacy SPM validates or derives its declarations before scoping.
        if legacy_profile is not None:
            tables = dataset.data.entity_data
            if stored_legacy is None:
                person = tables["person"]
                legacy_columns = {
                    "person": [
                        "person_id",
                        person_link(person, "spm_unit"),
                        person_link(person, "household"),
                        "person_support_channel",
                        "RELSHIPP",
                        "is_household_head",
                        "is_household_spouse",
                        INDEPENDENCE_ROLE,
                    ],
                    "household": ["household_id", "TYPEHUGQ"],
                }
            else:
                legacy_columns = {
                    "person": [INDEPENDENCE_ROLE],
                    "spm_unit": [UNIVERSE_VARIABLE],
                }
            for entity, columns in legacy_columns.items():
                frame = pd.DataFrame(tables[entity])
                _hash_input_table(
                    digest, entity, frame.loc[:, frame.columns.isin(columns)]
                )

        pending_renames = pending_legacy_input_renames(dict.fromkeys(input_variables))
        model_inputs = input_variables - _POPULATION_ID_COLUMNS
        for entity, table in scoped_tables.items():
            frame = pd.DataFrame(table)
            columns = model_inputs | {
                US_ENTITY_ID_COLUMNS[entity],
                f"{entity}_weight",
            }
            if entity == "person":
                for group, native in US_PERSON_ENTITY_ID_COLUMNS.items():
                    columns.add(
                        native if native in frame else US_ENTITY_ID_COLUMNS[group]
                    )
                if "would_claim_wic" in pending_renames and (
                    "would_claim_wic" in frame
                    and "takes_up_wic_if_eligible" not in frame
                ):
                    columns.add("person_support_channel")
            columns.update(
                legacy for legacy, live in pending_renames.items() if live not in frame
            )
            _hash_input_table(digest, entity, frame.loc[:, frame.columns.isin(columns)])

        return {
            "input_sha256": digest.hexdigest(),
            "runtime_packages": runtime_packages or _us_runtime_versions(),
            "variable_changes": {"added": added, "removed": removed},
        }

    def _matches_cached_output(
        self, simulation: "Simulation", cached: "Simulation"
    ) -> bool:
        if cached.output_dataset is None:
            return False
        # A fresh run would refuse these inputs, so no cached output serves them.
        if _annual_history_problem(simulation.dataset) is not None:
            return False
        identity = cached.output_dataset.metadata.get("output_identity")
        return identity == self._output_cache_identity(simulation, identity)

    def load(self, simulation):
        self._validate_cached_output()
        return super().load(simulation)

    # --- run -------------------------------------------------------------
    def run(self, simulation: "Simulation") -> "Simulation":
        self.require_data_certification()
        from policyengine_us import Microsimulation

        from policyengine.utils.parametric_reforms import (
            build_reform_dict,
            merge_reform_dicts,
        )

        assert isinstance(simulation.dataset, PolicyEngineUSDataset)

        runtime_packages = _us_runtime_versions()
        dataset = simulation.dataset
        annual_family = dataset.metadata.get("annual_dataset_family")
        if (
            annual_family
            and simulation.scoping_strategy is not None
            and simulation.scoping_strategy.strategy_type == "weight_replacement"
        ):
            raise ValueError(
                "Annual national datasets require row filters; positional weight replacement lacks certified year and ID alignment"
            )
        annual_problem = _annual_history_problem(dataset)
        if annual_problem is not None:
            raise ValueError(annual_problem)
        scoped_data = self._scoped_input_tables(simulation)
        source_dataset = dataset

        # BACKWARD COMPATIBILITY (#597, #598): a legacy certified source
        # carries no SPM declarations. A year file cut from one stores them;
        # a run straight over one derives them now (see ``legacy_spm``).
        legacy_spm = legacy_spm_for_run(dataset)
        if annual_family and legacy_spm is not None:
            raise ValueError(
                "Annual dataset families do not support legacy SPM declarations."
            )

        if simulation.scoping_strategy is not None:
            dataset = PolicyEngineUSDataset(
                id=dataset.id + "_scoped",
                name=dataset.name,
                description=dataset.description,
                # Derived in-memory copy: no filepath, so it can never be
                # persisted back over the shared source file it was filtered
                # from.
                filepath=None,
                year=dataset.year,
                is_output_dataset=dataset.is_output_dataset,
                data=USYearData(
                    person=scoped_data["person"],
                    marital_unit=scoped_data["marital_unit"],
                    family=scoped_data["family"],
                    spm_unit=scoped_data["spm_unit"],
                    tax_unit=scoped_data["tax_unit"],
                    household=scoped_data["household"],
                ),
            )

        # US requires reforms at Microsimulation construction time
        # (unlike UK which supports p.update() after construction).
        policy_reform = build_reform_dict(simulation.policy)
        dynamic_reform = build_reform_dict(simulation.dynamic)
        reform_dict = merge_reform_dicts(policy_reform, dynamic_reform)

        class InputMicrosimulation(Microsimulation):
            # The caller already supplied the entire dataset. The country
            # default would load another population before we build this one.
            default_dataset = None

        if annual_family:
            annual_inputs = _ordinary_annual_inputs(source_dataset, dataset)
            microsim = Microsimulation(
                dataset=annual_inputs,
                reform=reform_dict,
                spm=simulation.spm_config,
                default_input_period=dataset.year,
            )
            microsim.default_calculation_period = dataset.year
            if microsim.baseline is not None:
                microsim.baseline.default_calculation_period = dataset.year
        else:
            microsim = InputMicrosimulation(
                situation={},
                reform=reform_dict,
                spm=simulation.spm_config,
                default_input_period=dataset.year,
            )
        legacy_spm_mode = None
        if legacy_spm is not None:
            # BACKWARD COMPATIBILITY (#597, #598): after construction, so every
            # policy and structural reform is in place, and before populations
            # are built, so stored declarations load as inputs in the reform
            # and its current-law copy (built here if core has not built it).
            legacy_spm_mode = prepare_microsimulation(microsim)
        # Use ``microsim.tax_benefit_system``, not the module-level
        # ``system``: ``Microsimulation.__init__`` applies structural
        # reforms (e.g. ``gov.contrib.ctc.*``) to its per-sim system but
        # leaves the module-level one untouched. Building populations
        # against the module-level system would hide reform-registered
        # variables like ``ctc_minimum_refundable_amount`` at calc time.
        # Renames already applied when the input data was cut (a
        # ``create_datasets`` year file stores the mapped input under its
        # live name) count as applied to this run's inputs too, so the
        # output's record keeps the whole chain.
        legacy_input_renames: dict[str, str] = dict(
            simulation.dataset.metadata.get(RENAMES_RECORD_KEY) or {}
        )
        if annual_family:
            # The country loader built the populations from every annual input
            # year. Map renamed stored inputs as managed_microsimulation does.
            legacy_input_renames.update(
                apply_legacy_input_renames_to_microsimulation(microsim)
            )
        else:
            if microsim.baseline is not None:
                legacy_input_renames.update(
                    self._build_simulation_from_dataset(
                        microsim.baseline,
                        dataset,
                        microsim.baseline.tax_benefit_system,
                    )
                )
            legacy_input_renames.update(
                self._build_simulation_from_dataset(
                    microsim, dataset, microsim.tax_benefit_system
                )
            )
        if legacy_spm is not None and legacy_spm.in_memory is not None:
            # BACKWARD COMPATIBILITY (#597, #598): declarations derived from a
            # raw legacy source are set on the simulation and its baseline.
            set_declarations(microsim, legacy_spm.in_memory, [dataset.year])

        input_variables = set(microsim.tax_benefit_system.variables)
        if microsim.baseline is not None:
            input_variables.update(microsim.baseline.tax_benefit_system.variables)
        output_identity = self._output_cache_identity(
            simulation,
            scoped_tables=scoped_data,
            input_variables=input_variables,
            runtime_packages=runtime_packages,
        )

        data = {
            "person": pd.DataFrame(),
            "marital_unit": pd.DataFrame(),
            "family": pd.DataFrame(),
            "spm_unit": pd.DataFrame(),
            "tax_unit": pd.DataFrame(),
            "household": pd.DataFrame(),
        }

        # ID columns should be preserved from input dataset, not calculated
        id_columns = {
            "person_id",
            "household_id",
            "marital_unit_id",
            "family_id",
            "spm_unit_id",
            "tax_unit_id",
        }
        weight_columns = {
            "person_weight",
            "household_weight",
            "marital_unit_weight",
            "family_weight",
            "spm_unit_weight",
            "tax_unit_weight",
        }

        # Copy ID and weight columns from input dataset.
        for entity in data.keys():
            input_df = pd.DataFrame(getattr(dataset.data, entity))
            entity_id_col = f"{entity}_id"
            entity_weight_col = f"{entity}_weight"

            if entity_id_col in input_df.columns:
                data[entity][entity_id_col] = input_df[entity_id_col].values
            if entity_weight_col in input_df.columns:
                data[entity][entity_weight_col] = input_df[entity_weight_col].values

        # Person entity also needs person-level group ID columns so that
        # downstream joins (e.g. person->tax_unit) work.
        person_input_df = pd.DataFrame(dataset.data.person)
        for entity in US_GROUP_ENTITIES:
            target_col = f"{entity}_id"
            native_col = f"person_{target_col}"
            source_col = (
                native_col if native_col in person_input_df.columns else target_col
            )
            if source_col in person_input_df.columns:
                data["person"][target_col] = person_input_df[source_col].values

        # Calculate non-ID, non-weight variables from simulation.
        # ``resolve_entity_variables`` merges bundled defaults with
        # caller-supplied ``simulation.extra_variables``; unknown
        # entity keys or variable names raise with close-match hints.
        for entity, variables in self.resolve_entity_variables(simulation).items():
            # Country populations use their own ID order. Restore each native
            # table's order before attaching values to its IDs and weights.
            input_ids = pd.DataFrame(getattr(dataset.data, entity))[f"{entity}_id"]
            output_order = pd.Index(microsim.populations[entity].ids).get_indexer(
                input_ids
            )
            if (output_order < 0).any():
                raise ValueError(f"Missing {entity}_id in simulation output")
            for var in variables:
                if var not in id_columns and var not in weight_columns:
                    data[entity][var] = microsim.calculate(
                        var, period=simulation.dataset.year, map_to=entity
                    ).values[output_order]

        data["person"] = MicroDataFrame(data["person"], weights="person_weight")
        data["marital_unit"] = MicroDataFrame(
            data["marital_unit"], weights="marital_unit_weight"
        )
        data["family"] = MicroDataFrame(data["family"], weights="family_weight")
        data["spm_unit"] = MicroDataFrame(data["spm_unit"], weights="spm_unit_weight")
        data["tax_unit"] = MicroDataFrame(data["tax_unit"], weights="tax_unit_weight")
        data["household"] = MicroDataFrame(
            data["household"], weights="household_weight"
        )

        output_metadata = {
            "output_identity": output_identity,
            "spm_config": dict(microsim.spm_config),
            RENAMES_RECORD_KEY: dict(sorted(legacy_input_renames.items())),
        }
        if annual_family:
            output_metadata["annual_input_sources"] = deepcopy(
                source_dataset.metadata["annual_input_sources"]
            )
        if legacy_spm is not None:
            output_metadata[LEGACY_SPM_RECORD_KEY] = legacy_spm.record.model_copy(
                update={"model_mode": legacy_spm_mode}
            ).model_dump(mode="json")
        simulation.output_dataset = PolicyEngineUSDataset(
            id=simulation.id,
            name=dataset.name,
            description=dataset.description,
            filepath=str(_output_dataset_filepath(simulation)),
            year=simulation.dataset.year,
            is_output_dataset=True,
            metadata=output_metadata,
            data=USYearData(
                person=data["person"],
                marital_unit=data["marital_unit"],
                family=data["family"],
                spm_unit=data["spm_unit"],
                tax_unit=data["tax_unit"],
                household=data["household"],
            ),
        )
        simulation.spm_receipt = SPMProvenance.model_validate(
            calculation_provenance(microsim)
        )
        simulation.spm = SPMSelection.model_validate(microsim.spm_config)

    def _build_simulation_from_dataset(self, microsim, dataset, system):
        """Build a PolicyEngine Core simulation from dataset entity IDs.

        Mirrors the policyengine-uk pattern of instantiating entities from
        IDs first and then setting variable inputs. Handles both the legacy
        ``person_X_id`` and the ``X_id`` column-naming conventions.

        Stored columns the engine has since renamed are mapped onto their
        live inputs (see ``legacy_inputs.LEGACY_INPUT_RENAMES``).

        Every ID and dataset column it stores is added to
        ``microsim.input_variables``, which policyengine-core fills only at
        construction, before any of them is stored.

        Stored Social Security benefits become reported amounts, to which the
        engine applies a benefit reform, and are listed under those names. The
        engine converts the benefits a simulation is built with, and treats one
        stored later as final.

        Returns:
            The legacy input renames applied, ``{legacy: live}``.
        """
        import numpy as np
        from policyengine_core.simulations.simulation_builder import (
            SimulationBuilder,
        )
        from policyengine_us.tools.social_security_inputs import (
            migrate_social_security_inputs,
        )
        from spm_calculator.policyengine_adapter import validate_policyengine_inputs

        validate_policyengine_inputs(dataset.data.entity_data)
        _validate_entity_ids(dataset.data.entity_data)

        # These validated entity tables are a population even though the
        # country constructor received situation={} rather than a Core Dataset.
        # Set context before inputs so dataset-only SPM protections also apply.
        microsim.is_over_dataset = True

        builder = SimulationBuilder()
        builder.populations = system.instantiate_entities()

        person_data = pd.DataFrame(dataset.data.person)

        household_id_col = (
            "person_household_id"
            if "person_household_id" in person_data.columns
            else "household_id"
        )
        marital_unit_id_col = (
            "person_marital_unit_id"
            if "person_marital_unit_id" in person_data.columns
            else "marital_unit_id"
        )
        family_id_col = (
            "person_family_id"
            if "person_family_id" in person_data.columns
            else "family_id"
        )
        spm_unit_id_col = (
            "person_spm_unit_id"
            if "person_spm_unit_id" in person_data.columns
            else "spm_unit_id"
        )
        tax_unit_id_col = (
            "person_tax_unit_id"
            if "person_tax_unit_id" in person_data.columns
            else "tax_unit_id"
        )

        # The builder requires membership IDs and declared population IDs to
        # describe the same groups. Check explicitly before its positional
        # membership mapping can silently attach a person to a different group.
        for entity, link in {
            "household": household_id_col,
            "marital_unit": marital_unit_id_col,
            "family": family_id_col,
            "spm_unit": spm_unit_id_col,
            "tax_unit": tax_unit_id_col,
        }.items():
            if link not in person_data or person_data[link].isna().any():
                raise ValueError(f"Missing nonnull person {link} membership")
            entity_ids = pd.DataFrame(getattr(dataset.data, entity))[f"{entity}_id"]
            if set(entity_ids) != set(person_data[link]):
                raise ValueError(
                    f"Native {entity}_id values must match person {link} memberships"
                )

        builder.declare_person_entity("person", person_data["person_id"].values)
        builder.declare_entity(
            "household", np.unique(person_data[household_id_col].values)
        )
        builder.declare_entity(
            "spm_unit", np.unique(person_data[spm_unit_id_col].values)
        )
        builder.declare_entity("family", np.unique(person_data[family_id_col].values))
        builder.declare_entity(
            "tax_unit", np.unique(person_data[tax_unit_id_col].values)
        )
        builder.declare_entity(
            "marital_unit", np.unique(person_data[marital_unit_id_col].values)
        )

        builder.join_with_persons(
            builder.populations["household"],
            person_data[household_id_col].values,
            np.array(["member"] * len(person_data)),
        )
        builder.join_with_persons(
            builder.populations["spm_unit"],
            person_data[spm_unit_id_col].values,
            np.array(["member"] * len(person_data)),
        )
        builder.join_with_persons(
            builder.populations["family"],
            person_data[family_id_col].values,
            np.array(["member"] * len(person_data)),
        )
        builder.join_with_persons(
            builder.populations["tax_unit"],
            person_data[tax_unit_id_col].values,
            np.array(["member"] * len(person_data)),
        )
        builder.join_with_persons(
            builder.populations["marital_unit"],
            person_data[marital_unit_id_col].values,
            np.array(["member"] * len(person_data)),
        )

        microsim.build_from_populations(builder.populations)

        stored_tables = {}
        stored_inputs: list[str] = []
        for entity_name, entity_df in [
            ("person", dataset.data.person),
            ("household", dataset.data.household),
            ("spm_unit", dataset.data.spm_unit),
            ("family", dataset.data.family),
            ("tax_unit", dataset.data.tax_unit),
            ("marital_unit", dataset.data.marital_unit),
        ]:
            df = pd.DataFrame(entity_df).set_index(f"{entity_name}_id", drop=False)
            df = df.loc[microsim.populations[entity_name].ids]
            stored_tables[entity_name] = df
            # Declaring population IDs does not populate the live ID variables:
            # person_id would otherwise calculate a new regional row number.
            # Keep the native inputs for ID-keyed formulas as well as structure.
            live_ids = {f"{entity_name}_id": f"{entity_name}_id"}
            if entity_name == "person":
                live_ids.update(
                    person_household_id=household_id_col,
                    person_marital_unit_id=marital_unit_id_col,
                    person_family_id=family_id_col,
                    person_spm_unit_id=spm_unit_id_col,
                    person_tax_unit_id=tax_unit_id_col,
                )
            for live_name, column in live_ids.items():
                if live_name in system.variables:
                    microsim.set_input(live_name, dataset.year, df[column].values)
                    stored_inputs.append(live_name)
            for column in df.columns:
                if column not in _POPULATION_ID_COLUMNS and column in system.variables:
                    microsim.set_input(column, dataset.year, df[column].values)
                    stored_inputs.append(column)

        # policyengine-core lists ``input_variables`` only at construction, and
        # this simulation was constructed empty. ``marginal_tax_rate`` (and
        # through it ``cliff_gap`` and the labor-supply response) calculates
        # in a copy of the simulation after deleting every value whose
        # variable is not listed, so list what was stored (#781).
        _record_input_variables(microsim, stored_inputs)

        # The loop above skips columns the engine does not define, including
        # stored inputs it has since renamed. The tables are already in the
        # simulation's entity order.
        renames = apply_legacy_input_renames(microsim, {dataset.year: stored_tables})
        # ``run`` builds a reform's baseline with its own call to this method.
        migrate_social_security_inputs(microsim, include_baseline=False)
        return renames


def _us_runtime_versions() -> dict[str, str]:
    """Return package versions after checking them against the loaded runtime."""
    import spm_calculator

    from policyengine.provenance.loaded import loaded_versions

    names = ("policyengine", "policyengine-us", "policyengine-core", "spm-calculator")
    versions = {name: metadata.version(name) for name in names}
    loaded = loaded_versions()
    if spm_calculator.__version__ != versions["spm-calculator"] or any(
        name in loaded and loaded[name] != version for name, version in versions.items()
    ):
        raise ValueError("Installed runtime changed after import")
    return versions


def _unmanaged_local_runtime_provenance(source):
    """Record the local file hash and the versions of the loaded packages."""
    from policyengine.utils.hashing import sha256_file

    versions = _us_runtime_versions()
    provenance = build_runtime_dataset_provenance(source.source_uri, source.path, None)
    provenance.update(
        data_selection="explicit_local_unmanaged",
        compatibility_basis="unverified_explicit_local_unmanaged",
        certified_by=None,
        country_id="us",
        model_package="policyengine-us",
        model_version=versions["policyengine-us"],
        policyengine_version=versions["policyengine"],
        runtime_packages=versions,
        runtime_dataset_sha256=sha256_file(Path(source.path)),
    )
    return provenance


def _native_local_dataset(source, native_input_period):
    """Set a native descriptor's clock before country input migrations."""
    from policyengine_core.data import Dataset as CoreDataset
    from policyengine_core.periods import ETERNITY, MONTH, YEAR, period

    if Path(source.path).suffix != ".h5":
        raise ValueError("native_input_period requires a .h5 TIME_PERIOD_ARRAYS file")
    _require_self_contained_hdf5(source.path)
    try:
        descriptor = CoreDataset.from_file(source.path)
    except IndexError as error:
        # Core probes the first H5 root key before returning a descriptor.
        raise ValueError("Native input data cannot be empty") from error
    if descriptor.data_format != CoreDataset.TIME_PERIOD_ARRAYS:
        raise ValueError("native_input_period requires TIME_PERIOD_ARRAYS data")
    # Core infers the clock from the first field. Inspect the native structure
    # without reading vector payloads, then replace that inference explicitly.
    with descriptor.load() as arrays:
        if len(arrays) == 0:
            raise ValueError("Native input data cannot be empty")
        for name, values in arrays.items():
            if not hasattr(values, "keys") or len(values) == 0:
                raise ValueError(f"Native input {name!r} must contain period arrays")
            for key, vector in values.items():
                declared = period(key)
                if declared.unit not in (YEAR, MONTH, ETERNITY) or (
                    declared.unit != ETERNITY and declared.size != 1
                ):
                    raise ValueError(f"Unsupported native input period {key!r}")
                if not hasattr(vector, "shape") or len(vector.shape) != 1:
                    raise ValueError(f"Native input {name!r}/{key} must be a vector")
    descriptor.time_period = native_input_period
    return descriptor


def _annual_data_dir(filepath, manifest, dataset_name: str) -> Path:
    """The data folder an annual year file was materialized into.

    A bundle key's file lives at ``<data folder>/.annual-sources/<key>/<release
    path>``, so the data folder is what precedes that entry in the file's
    path. The entry has a fixed length, so a folder of the cache's name inside
    the release path cannot move it. The key hashes source fields that the
    recorded pins leave out (repository type, metadata digest), so any cache
    key is accepted; the release path must match. Earlier years are fetched
    into, and reused from, that folder. A file found elsewhere fetches them
    into the default data folder instead, and so does the entry spelled
    another way (in another letter case on a case-insensitive volume, say).
    A respelled entry arises only from a file path the caller supplies, such
    as an edited description, a ``load_long_term_datasets`` folder or
    template, or a file path set by hand: the certified annual loaders record
    the entry's own spelling. Falling back costs at most a fetch, never other
    bytes, since each fetched year is checked against its pins. Either way,
    offline, the run fails unless the default folder already holds those
    years at their current cache entries.
    """
    if not filepath or dataset_name not in manifest.datasets:
        return DEFAULT_DATA_DIR
    release = PurePosixPath(manifest.datasets[dataset_name].path).parts
    parts = Path(filepath).parts
    start = len(parts) - len(release) - 2
    if (
        start < 0
        or parts[start] != ANNUAL_SOURCE_CACHE_DIR
        or not _is_annual_cache_key(parts[start + 1])
        or parts[start + 2 :] != release
    ):
        return DEFAULT_DATA_DIR
    return Path(*parts[:start]) if start else Path(".")


def _is_annual_cache_key(name: str) -> bool:
    """Whether a folder name is an annual cache key (a SHA-256 hex digest)."""
    return len(name) == 64 and all(c in "0123456789abcdef" for c in name)


def _ordinary_annual_inputs(source_dataset, scoped_dataset):
    """Use the country's loader and response normalization for every input year."""
    from policyengine_us.data import USMultiYearDataset, USSingleYearDataset

    references = source_dataset.metadata.get("annual_input_sources")
    if not references or str(source_dataset.year) not in references:
        raise ValueError("Annual simulation requires recorded source and history pins")
    manifest = get_release_manifest("us")
    selected = references[str(source_dataset.year)]["dataset"]
    if references != _annual_input_sources(manifest, selected, source_dataset.year):
        raise ValueError("Annual input history differs from the certified family pins")
    data_dir = _annual_data_dir(source_dataset.filepath, manifest, selected)
    _validate_entity_ids(scoped_dataset.data.entity_data)
    keep_ids = scoped_dataset.data.household["household_id"]
    singles = []
    for year_text, reference in sorted(
        references.items(), key=lambda item: int(item[0])
    ):
        year = int(year_text)
        if year > source_dataset.year:
            raise ValueError("Annual history cannot include future input years")
        if year == source_dataset.year:
            frames = scoped_dataset.data.entity_data
        else:
            # By the recorded key, in the selected year's data folder; the
            # URI and SHA-256 are checked against the record below.
            source = materialize_dataset(
                "us",
                reference["dataset"],
                year=year,
                data_dir=data_dir,
            )
            digest = (
                source.bundle_dataset.sha256
                if source.bundle_dataset is not None
                else sha256_file(Path(source.path))
            )
            if source.source_uri != reference["uri"] or digest != reference["sha256"]:
                raise ValueError(
                    f"Annual {year} input no longer matches recorded history pins"
                )
            earlier = _annual_dataset(
                source,
                reference["dataset"],
                year,
                base_year=min(int(input_year) for input_year in references),
            )
            _validate_annual_tables(
                source_dataset.data.entity_data, earlier.data.entity_data, year
            )
            frames = filter_dataset_by_household_ids(
                earlier.data.entity_data, US_GROUP_ENTITIES, keep_ids
            )
        # Country datasets require native membership names to distinguish
        # person links from each group's own ID column when flattening tables.
        native = {
            entity: pd.DataFrame(frame).copy(deep=False)
            for entity, frame in frames.items()
        }
        person = native["person"]
        for entity in US_GROUP_ENTITIES:
            bare, link = f"{entity}_id", f"person_{entity}_id"
            if bare in person:
                person = (
                    person.drop(columns=[bare])
                    if link in person
                    else person.rename(columns={bare: link})
                )
        native["person"] = person
        singles.append(USSingleYearDataset(**native, time_period=year))
    return USMultiYearDataset(datasets=singles)


_annual_calculation_active = ContextVar("annual_calculation_active", default=False)


def _validate_annual_period(period, years):
    # Use the engine's period parser so monthly and multi-year requests obey
    # exactly the same syntax as the country API. This does not calculate policy.
    from policyengine_core.periods import period as parse_period

    parsed = parse_period(period)
    if parsed.unit == "eternity":
        return
    if any(
        year not in years for year in range(parsed.start.year, parsed.stop.year + 1)
    ):
        raise ValueError(
            f"Requested period {period!r} is outside annual dataset coverage: {list(years)}"
        )


class _AnnualDatasetCoverage:
    """Guard external requests, preserving formula lookbacks and monthly calls."""

    def _with_annual_coverage(self, method, variable, period, *args, **kwargs):
        if _annual_calculation_active.get():
            return method(variable, period, *args, **kwargs)
        _validate_annual_period(
            self.default_calculation_period if period is None else period,
            self._annual_years,
        )
        token = _annual_calculation_active.set(True)
        try:
            return method(variable, period, *args, **kwargs)
        finally:
            _annual_calculation_active.reset(token)

    def calculate(self, variable_name, period=None, *args, **kwargs):
        return self._with_annual_coverage(
            super().calculate, variable_name, period, *args, **kwargs
        )

    def calculate_add(self, variable_name, period=None, *args, **kwargs):
        return self._with_annual_coverage(
            super().calculate_add, variable_name, period, *args, **kwargs
        )

    def calculate_divide(self, variable_name, period=None, *args, **kwargs):
        return self._with_annual_coverage(
            super().calculate_divide, variable_name, period, *args, **kwargs
        )

    def calculate_dataframe(self, variable_names, period=None, *args, **kwargs):
        return self._with_annual_coverage(
            super().calculate_dataframe, variable_names, period, *args, **kwargs
        )


def _annual_managed_microsimulation(
    *,
    dataset: Optional[str],
    years: Optional[list[int]],
    allow_unmanaged: bool,
    selection,
    annual_years: dict[int, str],
    manifest,
    kwargs: dict,
):
    """Construct a managed microsimulation over a certified annual family."""
    from policyengine_core.periods import period as parse_period
    from policyengine_us import Microsimulation
    from policyengine_us.data import USMultiYearDataset, USSingleYearDataset

    default_period = kwargs.get("default_calculation_period")
    if years is None:
        default_period = (
            datetime.date.today().year if default_period is None else default_period
        )
        parsed = parse_period(default_period)
        if parsed.unit == "eternity":
            raise ValueError("Select annual calculation years for an eternity default")
        selected_years = list(range(parsed.start.year, parsed.stop.year + 1))
    else:
        if not years or any(type(year) is not int or year < 1 for year in years):
            raise ValueError("years must contain positive integer calculation years")
        selected_years = sorted(set(years))
        if default_period is None:
            default_period = min(selected_years)
    for year in selected_years:
        _validate_annual_period(year, annual_years)
    _validate_annual_period(default_period, selected_years)
    input_years = {
        year: artifact
        for year, artifact in _dataset_years(
            manifest, dataset, include_history=True
        ).items()
        if year <= max(selected_years)
    }
    singles = []
    sources = {}
    materialized_for = {}
    pins = _annual_input_sources(manifest, dataset, max(input_years))
    for year in sorted(input_years):
        source = materialize_dataset(
            "us", input_years[year], year=year, allow_unmanaged=allow_unmanaged
        )
        _require_annual_pin(source, pins.get(str(year)), year)
        if source.bundle_dataset is not None and (
            legacy_spm_source(source.bundle_dataset.sha256) is not None
        ):
            raise ValueError(
                "Annual dataset families do not support legacy SPM declarations."
            )
        _validate_annual_file_year(source.path, year)
        record = _validate_annual_materialization(source.path, year, min(input_years))
        if record is not None:
            materialized_for[str(year)] = record["engine"]["version"]
        single = USSingleYearDataset(file_path=source.path, time_period=year)
        if singles:
            _validate_annual_tables(
                {
                    entity: getattr(singles[0], entity)
                    for entity in singles[0].table_names
                },
                {entity: getattr(single, entity) for entity in single.table_names},
                year,
            )
        singles.append(single)
        sources[year] = source

    class AnnualMicrosimulation(_AnnualDatasetCoverage, Microsimulation):
        _annual_years = tuple(selected_years)

    token = _annual_calculation_active.set(True)
    try:
        microsim = AnnualMicrosimulation(
            dataset=USMultiYearDataset(datasets=singles), spm=selection, **kwargs
        )
        legacy_input_renames = apply_legacy_input_renames_to_microsimulation(microsim)
    finally:
        _annual_calculation_active.reset(token)
    # Core initializes this from the earliest dataset, overriding kwargs.
    microsim.default_calculation_period = default_period
    if getattr(microsim, "baseline", None) is not None:
        microsim.baseline.default_calculation_period = default_period
    microsim.policyengine_bundle = dict(us_latest.release_bundle)
    microsim.policyengine_bundle["annual_datasets"] = {
        str(year): build_runtime_dataset_provenance(
            source.source_uri,
            source.path,
            source.bundle_dataset,
            logical_name=input_years[year],
        )
        for year, source in sources.items()
    }
    # The policyengine-us version each projected year was materialized for;
    # its series were checked against the installed engine's before loading.
    microsim.policyengine_bundle["annual_materialized_for"] = materialized_for
    microsim.policyengine_bundle["annual_selected_years"] = selected_years
    microsim.policyengine_bundle["annual_loaded_years"] = sorted(sources)
    bytes_by_year = {
        str(year): Path(source.path).stat().st_size for year, source in sources.items()
    }
    microsim.policyengine_bundle["annual_input_bytes_by_year"] = bytes_by_year
    microsim.policyengine_bundle["annual_input_bytes"] = sum(bytes_by_year.values())
    source = sources[min(sources)]
    microsim.policyengine_bundle.update(
        build_runtime_dataset_provenance(
            source.source_uri, source.path, source.bundle_dataset
        )
    )
    microsim.policyengine_bundle["spm"] = dict(microsim.spm_config)
    microsim.policyengine_bundle[RENAMES_RECORD_KEY] = dict(
        sorted(legacy_input_renames.items())
    )
    return microsim


def managed_microsimulation(
    *,
    dataset: Optional[str] = None,
    years: Optional[list[int]] = None,
    allow_unmanaged: bool = False,
    spm: Optional[SPMSelection] = None,
    scoping_strategy: Optional[RowFilterStrategy] = None,
    native_input_period: Optional[str] = None,
    **kwargs,
):
    """Construct a US microsimulation from managed or explicit local data.

    By default this enforces the dataset selection from the bundled
    ``policyengine.py`` release manifest. Arbitrary dataset URIs require
    ``allow_unmanaged=True``.

    For an advertised annual family, ``years`` selects external calculation
    coverage. Its default follows ``default_calculation_period`` or the
    current calendar year. Load those years and every earlier advertised input
    year for formula lookbacks, without extending annual inputs or loading
    future years. External calculations outside the selected years raise
    ``ValueError``. Downloads and memory scale with this history prefix; use
    ``ensure_datasets(years=[...])`` to materialize only selected annual files.
    Annual families do not yet accept ``scoping_strategy`` or
    ``native_input_period``.

    Stored inputs the engine has since renamed are mapped onto their live
    inputs (see ``legacy_inputs.LEGACY_INPUT_RENAMES``), and the renames
    applied are recorded as ``policyengine_bundle["legacy_input_renames"]``.

    ``scoping_strategy=RowFilterStrategy(...)`` selects a fixed, closed
    household cohort from every native projected year before financial
    calculations. This retains earlier supplied income for lookbacks. The
    unscoped constructor continues to own projection and reform timing.

    Pass a four-digit year string such as ``native_input_period="2017"`` to
    bind both defaults before the first country constructor for an explicit
    local ``.h5`` TIME_PERIOD_ARRAYS file. The option preserves each array's
    period. Projection and scoping options are incompatible with this argument.
    The caller still selects the tax-benefit system and structural start date.
    """

    from policyengine_us import Microsimulation

    if "dataset" in kwargs:
        raise ValueError(
            "Pass `dataset=` directly to managed_microsimulation, not through "
            "**kwargs, so policyengine.py can enforce the release bundle."
        )

    manifest = get_release_manifest("us")
    annual_years = _dataset_years(manifest, dataset)
    if annual_years:
        if scoping_strategy is not None or native_input_period is not None:
            raise ValueError(
                "Annual dataset families do not yet support scoping_strategy "
                "or native_input_period."
            )
        return _annual_managed_microsimulation(
            dataset=dataset,
            years=years,
            allow_unmanaged=allow_unmanaged,
            selection=resolve_spm_selection(spm),
            annual_years=annual_years,
            manifest=manifest,
            kwargs=kwargs,
        )
    if years is not None:
        raise ValueError("years requires a certified annual dataset family")

    if native_input_period is not None:
        if (
            type(native_input_period) is not str
            or len(native_input_period) != 4
            or not native_input_period.isascii()
            or not native_input_period.isdigit()
            or not 1 <= int(native_input_period) <= 9999
        ):
            raise ValueError("native_input_period must be a four-digit annual period")
        if (
            not allow_unmanaged
            or type(dataset) is not str
            or "://" in dataset
            or dataset in get_release_manifest("us").datasets
            or not Path(dataset).expanduser().is_file()
        ):
            raise ValueError(
                "native_input_period requires an explicit local unmanaged file"
            )
        if scoping_strategy is not None or "dataset_end_year" in kwargs:
            raise ValueError(
                "native_input_period cannot project or scope its input data"
            )
        for option in ("default_input_period", "default_calculation_period"):
            if option in kwargs and kwargs[option] != native_input_period:
                raise ValueError(f"{option} must match native_input_period")
            kwargs[option] = native_input_period
        if Path(dataset).suffix != ".h5":
            raise ValueError(
                "native_input_period requires a .h5 TIME_PERIOD_ARRAYS file"
            )

    selection = resolve_spm_selection(spm)
    source = materialize_dataset(
        "us",
        dataset,
        allow_unmanaged=allow_unmanaged,
    )
    # BACKWARD COMPATIBILITY (#597, #598): a legacy certified source carries
    # no SPM declarations, so derive them from its stored evidence and set
    # them on the simulation and its branches (see ``legacy_spm``).
    legacy_spm_record = None
    legacy_source = legacy_spm_source(
        source.bundle_dataset.sha256 if source.bundle_dataset else None
    )
    if scoping_strategy is not None:
        if type(scoping_strategy) is not RowFilterStrategy:
            raise ValueError("Managed scoping supports only RowFilterStrategy.")
        if legacy_source is not None:
            raise ValueError(
                "Managed scoping does not support legacy SPM declarations."
            )

    explicit_local = (
        allow_unmanaged
        and dataset is not None
        and source.bundle_dataset is None
        and "://" not in source.source_uri
    )
    if explicit_local and not Path(source.path).is_file():
        raise ValueError(f"Explicit local US dataset must be a file: {source.path!r}")
    local_provenance = (
        _unmanaged_local_runtime_provenance(source) if explicit_local else None
    )
    constructor_dataset = source.path
    if native_input_period is not None:
        if not explicit_local:
            raise ValueError(
                "native_input_period requires an explicit local unmanaged file"
            )
        constructor_dataset = _native_local_dataset(source, native_input_period)
        local_provenance["native_input_period"] = native_input_period
    if explicit_local and native_input_period is None:
        _require_self_contained_hdf5(source.path)
    microsim = Microsimulation(dataset=constructor_dataset, spm=selection, **kwargs)
    scoping_record = None
    if scoping_strategy is not None:
        import gc

        from policyengine.tax_benefit_models.us.managed_scope import (
            scope_native_history,
        )

        scoped_dataset, scoping_record = scope_native_history(
            microsim.dataset, scoping_strategy, microsim.tax_benefit_system.variables
        )
        # Release the national input-only simulation before constructing the
        # scoped simulation. All retained data belong to copied scoped tables.
        del microsim
        gc.collect()
        scoped_kwargs = dict(kwargs)
        # A native multi-year dataset already contains the exact projected
        # horizon; country constructors accept this option only for single-year
        # inputs. Do not project or extend the scoped data a second time.
        scoped_kwargs.pop("dataset_end_year", None)
        microsim = Microsimulation(
            dataset=scoped_dataset, spm=selection, **scoped_kwargs
        )
    legacy_input_renames = apply_legacy_input_renames_to_microsimulation(microsim)
    if legacy_source is not None:
        declarations, years = derive_from_stored_tables(
            legacy_source, microsim.dataset, data_dir=Path(source.path).parent
        )
        mode = prepare_microsimulation(microsim)
        set_declarations(microsim, declarations, years)
        legacy_spm_record = declarations.record.model_copy(
            update={"model_mode": mode}
        ).model_dump(mode="json")
    if explicit_local:
        after_provenance = _unmanaged_local_runtime_provenance(source)
        if native_input_period is not None:
            after_provenance["native_input_period"] = native_input_period
        if after_provenance != local_provenance:
            raise ValueError(
                "Unmanaged local data or runtime changed during construction"
            )
        microsim.policyengine_bundle = local_provenance
    else:
        microsim.policyengine_bundle = dict(us_latest.release_bundle)
        microsim.policyengine_bundle.update(
            build_runtime_dataset_provenance(
                source.source_uri, source.path, source.bundle_dataset
            )
        )
    microsim.policyengine_bundle["spm"] = dict(microsim.spm_config)
    microsim.policyengine_bundle[RENAMES_RECORD_KEY] = dict(
        sorted(legacy_input_renames.items())
    )
    if legacy_spm_record is not None:
        microsim.policyengine_bundle[LEGACY_SPM_RECORD_KEY] = legacy_spm_record
    if scoping_record is not None:
        microsim.policyengine_bundle["scoping"] = scoping_record
    return microsim


us_latest = PolicyEngineUSLatest()
