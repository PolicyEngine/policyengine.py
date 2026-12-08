import datetime
import hashlib
import json
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Optional

import pandas as pd
from microdf import MicroDataFrame

from policyengine.core import TaxBenefitModel
from policyengine.core.scoping_strategy import RowFilterStrategy
from policyengine.provenance.dataset_materialization import (
    materialize_dataset,
)
from policyengine.provenance.manifest import get_release_manifest
from policyengine.tax_benefit_models.common import MicrosimulationModelVersion
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)
from policyengine.tax_benefit_models.common.model_version import (
    output_dataset_filepath as _output_dataset_filepath,
)

from .datasets import (
    US_ENTITY_ID_COLUMNS,
    US_PERSON_ENTITY_ID_COLUMNS,
    PolicyEngineUSDataset,
    USYearData,
    _require_self_contained_hdf5,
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
        from policyengine.core.scoping_strategy import (
            RegionGroupStrategy,
            RowFilterStrategy,
            scoping_requested_columns,
        )
        from policyengine.utils.entity_utils import filter_dataset_by_household_ids

        if not isinstance(
            simulation.scoping_strategy, (RowFilterStrategy, RegionGroupStrategy)
        ):
            return simulation.scoping_strategy.apply(
                entity_data=tables,
                group_entities=US_GROUP_ENTITIES,
                year=dataset.year,
            )

        requested_cols = scoping_requested_columns(simulation.scoping_strategy)
        tables_for_scoping = tables
        hh_for_scoping = tables.get("household")
        if hh_for_scoping is not None and len(hh_for_scoping) > 0:
            import numpy as np
            from microcosm.geo import GeographyConflictError
            from microcosm.geo.countries.us import (
                COUNTY_FLAG_CONDITIONS,
                PLACE_FLAG_CONDITIONS,
                STATE_FIPS_TO_CODE,
                STATE_FLAG_CONDITIONS,
            )

            from policyengine.geography import _get_country_resolver

            n_hh = len(hh_for_scoping)
            if "block_geoid" in hh_for_scoping.columns:
                raw_bg = hh_for_scoping["block_geoid"].to_numpy()
                bg_list = [
                    ""
                    if pd.isna(v)
                    else (v.decode("utf-8") if isinstance(v, bytes) else str(v)).strip()
                    for v in raw_bg.tolist()
                ]
            else:
                bg_list = [""] * n_hh

            us_resolver = _get_country_resolver("us")
            us_derived_cols = {
                "block_geoid",
                "state_fips",
                "state_code",
                "state_name",
                "state_code_str",
                "county_fips",
                "county",
                "county_str",
                "tract_geoid",
                "place_fips",
                "cbsa_code",
                "zcta",
                "zip_code",
                "congressional_district_geoid",
                "sldu",
                "sldl",
                "puma",
                "school_district",
            }
            need_geo_reconcile = any(b != "" for b in bg_list) or bool(
                requested_cols & us_derived_cols
            )
            if need_geo_reconcile:
                bg_vals = np.array(bg_list, dtype=str)
                bg_attrs = us_resolver.lookup(bg_vals)
                matched_mask = bg_attrs.matched.copy()
                # For unmatched/legacy-only rows, resolve from legacy US geo columns
                # when a requested scoping column is missing or derived.
                if (not matched_mask.all()) and bool(requested_cols & us_derived_cols):
                    us_constraint_cols = [
                        c
                        for c in (
                            "state_fips",
                            "state_code",
                            "state_name",
                            "state_code_str",
                            "county_fips",
                            "county",
                            "county_str",
                            "tract_geoid",
                            "place_fips",
                            "cbsa_code",
                            "zcta",
                            "zip_code",
                            "three_digit_zip_code",
                            "congressional_district_geoid",
                            "sldu",
                            "sldl",
                            "puma",
                            "school_district",
                            *COUNTY_FLAG_CONDITIONS.keys(),
                            *PLACE_FLAG_CONDITIONS.keys(),
                            *STATE_FLAG_CONDITIONS.keys(),
                        )
                        if c in hh_for_scoping.columns
                    ]
                    if us_constraint_cols:
                        filled_any = False
                        for row_idx in range(n_hh):
                            if matched_mask[row_idx]:
                                continue
                            row_c: dict[str, object] = {}
                            for c in us_constraint_cols:
                                raw_v = hh_for_scoping[c].iloc[row_idx]
                                if pd.isna(raw_v):
                                    continue
                                if isinstance(raw_v, (bool, np.bool_)):
                                    row_c[c] = bool(raw_v)
                                elif isinstance(raw_v, (int, np.integer)):
                                    if c == "state_fips" and int(raw_v) <= 0:
                                        continue
                                    row_c[c] = int(raw_v)
                                else:
                                    s_v = (
                                        raw_v.decode("utf-8")
                                        if isinstance(raw_v, bytes)
                                        else str(raw_v)
                                    ).strip()
                                    if not s_v or s_v.upper() == "UNKNOWN":
                                        continue
                                    row_c[c] = s_v
                            if row_c:
                                try:
                                    res = us_resolver.resolve(row_c)
                                    if res.anchor:
                                        bg_list[row_idx] = res.anchor
                                        filled_any = True
                                except GeographyConflictError:
                                    pass
                        if filled_any:
                            bg_vals = np.array(bg_list, dtype=str)
                            bg_attrs = us_resolver.lookup(bg_vals)
                            matched_mask = bg_attrs.matched

                if matched_mask.any():
                    hh_reconciled = hh_for_scoping.copy()
                    sf_derived = np.array(
                        [
                            int(b[:2]) if m and len(b) >= 2 and b[:2].isdigit() else 0
                            for m, b in zip(matched_mask.tolist(), bg_vals.tolist())
                        ],
                        dtype=np.int64,
                    )
                    st_code_derived = np.array(
                        [
                            STATE_FIPS_TO_CODE.get(int(s), "") if m else ""
                            for m, s in zip(matched_mask.tolist(), sf_derived.tolist())
                        ],
                        dtype=object,
                    )
                    cf_derived = np.array(
                        [
                            b[:5] if m and len(b) >= 5 else ""
                            for m, b in zip(matched_mask.tolist(), bg_vals.tolist())
                        ],
                        dtype=object,
                    )
                    tract_derived = np.array(
                        [
                            b[:11] if m and len(b) >= 11 else ""
                            for m, b in zip(matched_mask.tolist(), bg_vals.tolist())
                        ],
                        dtype=object,
                    )
                    county_name_derived: Optional[np.ndarray] = None
                    county_idx_derived: Optional[np.ndarray] = None
                    if (
                        "county" in hh_reconciled.columns
                        or "county_str" in hh_reconciled.columns
                        or "county" in requested_cols
                        or "county_str" in requested_cols
                    ):
                        try:
                            from policyengine_us.tools.geography.block_resolver import (
                                _county_lookup_tables,
                            )
                            from policyengine_us.variables.household.demographic.geographic.county.county_enum import (
                                County,
                            )

                            name_to_fips, _, idx_to_fips = _county_lookup_tables()
                            fips_to_name = {v: k for k, v in name_to_fips.items()}
                            fips_to_idx = {v: k for k, v in idx_to_fips.items()}
                            unknown_idx = County._member_names_.index("UNKNOWN")
                            county_name_derived = np.array(
                                [
                                    fips_to_name.get(cf, "UNKNOWN") if m else "UNKNOWN"
                                    for m, cf in zip(
                                        matched_mask.tolist(), cf_derived.tolist()
                                    )
                                ],
                                dtype=object,
                            )
                            county_idx_derived = np.array(
                                [
                                    fips_to_idx.get(cf, unknown_idx)
                                    if m
                                    else unknown_idx
                                    for m, cf in zip(
                                        matched_mask.tolist(), cf_derived.tolist()
                                    )
                                ],
                                dtype=np.int64,
                            )
                        except Exception:
                            county_name_derived = None
                            county_idx_derived = None

                    us_col_map: dict[str, np.ndarray] = {
                        "block_geoid": bg_vals.astype(object),
                        "state_fips": sf_derived,
                        "state_code": st_code_derived,
                        "state_name": st_code_derived,
                        "state_code_str": st_code_derived,
                        "county_fips": cf_derived,
                        "tract_geoid": tract_derived,
                        "place_fips": bg_attrs.place_fips.astype(object),
                        "cbsa_code": bg_attrs.cbsa_code.astype(object),
                        "zcta": bg_attrs.zcta.astype(object),
                        "zip_code": bg_attrs.zcta.astype(object),
                        "congressional_district_geoid": bg_attrs.congressional_district_geoid,
                        "sldu": bg_attrs.sldu.astype(object),
                        "sldl": bg_attrs.sldl.astype(object),
                        "puma": bg_attrs.puma.astype(object),
                        "school_district": bg_attrs.school_district.astype(object),
                    }
                    if county_name_derived is not None:
                        if (
                            "county" in hh_reconciled.columns
                            and pd.api.types.is_integer_dtype(
                                hh_reconciled["county"].dtype
                            )
                            and county_idx_derived is not None
                        ):
                            us_col_map["county"] = county_idx_derived
                        else:
                            us_col_map["county"] = county_name_derived
                        us_col_map["county_str"] = county_name_derived

                    for col_k, derived_arr in us_col_map.items():
                        if col_k in hh_reconciled.columns:
                            existing_vals = hh_reconciled[col_k].to_numpy()
                            if np.issubdtype(derived_arr.dtype, np.integer):
                                hh_reconciled[col_k] = np.where(
                                    matched_mask,
                                    derived_arr,
                                    existing_vals,
                                )
                            else:
                                hh_reconciled[col_k] = np.where(
                                    matched_mask,
                                    derived_arr,
                                    existing_vals.astype(object),
                                )
                        elif col_k in requested_cols:
                            hh_reconciled[col_k] = derived_arr
                    tables_for_scoping = {
                        **tables,
                        "household": hh_reconciled,
                    }

        scoped_filtered = simulation.scoping_strategy.apply(
            entity_data=tables_for_scoping,
            group_entities=US_GROUP_ENTITIES,
            year=dataset.year,
        )
        keep_ids = set(
            pd.DataFrame(scoped_filtered["household"])["household_id"].values
        )
        return filter_dataset_by_household_ids(
            tables,
            US_GROUP_ENTITIES,
            keep_ids,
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
        scoped_data = self._scoped_input_tables(simulation)

        # BACKWARD COMPATIBILITY (#597, #598): a legacy certified source
        # carries no SPM declarations. A year file cut from one stores them;
        # a run straight over one derives them now (see ``legacy_spm``).
        legacy_spm = legacy_spm_for_run(dataset)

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
            # and its baseline.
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

        Returns:
            The legacy input renames applied, ``{legacy: live}``.
        """
        import numpy as np
        from policyengine_core.simulations.simulation_builder import (
            SimulationBuilder,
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
        microsim._loading_dataset = True
        try:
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
                    if (
                        column not in _POPULATION_ID_COLUMNS
                        and column in system.variables
                    ):
                        col_values = df[column].values
                        if entity_name == "household" and column.startswith("in_"):
                            col_series = df[column]
                            na_mask = pd.isna(col_series).to_numpy()
                            if na_mask.any():
                                null_map = getattr(
                                    microsim, "_dataset_null_flag_rows", None
                                )
                                if null_map is None:
                                    null_map = {}
                                    microsim._dataset_null_flag_rows = null_map
                                null_map[(str(dataset.year), str(column))] = set(
                                    np.flatnonzero(na_mask).tolist()
                                )
                                obj_vals = np.asarray(col_series, dtype=object).tolist()
                                col_values = np.array(
                                    [
                                        False if is_na else bool(v)
                                        for is_na, v in zip(na_mask.tolist(), obj_vals)
                                    ],
                                    dtype=bool,
                                )
                        microsim.set_input(column, dataset.year, col_values)
                        stored_inputs.append(column)

            try:
                from policyengine_us.tools.geography.block_resolver import (
                    reconcile_dataset_geography,
                )

                reconcile_dataset_geography(microsim)
                if (
                    "block_geoid" in system.variables
                    and "block_geoid" not in stored_inputs
                    and microsim.get_holder("block_geoid").get_known_periods()
                ):
                    stored_inputs.append("block_geoid")
            except ImportError:
                pass
        finally:
            microsim._loading_dataset = False

        # policyengine-core lists ``input_variables`` only at construction, and
        # this simulation was constructed empty. ``marginal_tax_rate`` (and
        # through it ``cliff_gap`` and the labor-supply response) calculates
        # in a copy of the simulation after deleting every value whose
        # variable is not listed, so list what was stored (#781).
        _record_input_variables(microsim, stored_inputs)

        # The loop above skips columns the engine does not define, including
        # stored inputs it has since renamed. The tables are already in the
        # simulation's entity order.
        return apply_legacy_input_renames(microsim, {dataset.year: stored_tables})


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


def managed_microsimulation(
    *,
    dataset: Optional[str] = None,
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
