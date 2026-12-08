import datetime
from typing import TYPE_CHECKING, Optional

import numpy as np
import pandas as pd
from microdf import MicroDataFrame

from policyengine.core import TaxBenefitModel
from policyengine.provenance.dataset_materialization import (
    materialize_dataset,
)
from policyengine.tax_benefit_models.common import MicrosimulationModelVersion
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)
from policyengine.tax_benefit_models.common.model_version import (
    output_dataset_filepath as _output_dataset_filepath,
)

from .datasets import PolicyEngineUKDataset, UKYearData

if TYPE_CHECKING:
    from policyengine.core.simulation import Simulation

UK_GROUP_ENTITIES = ["benunit", "household"]
UK_ENTITY_ID_COLUMNS = {
    "person": "person_id",
    "benunit": "benunit_id",
    "household": "household_id",
}
UK_HOUSEHOLD_PASSTHROUGH_COLUMNS = [
    "oa_code",
    "lsoa_code",
    "msoa_code",
    "constituency_code_oa",
    "la_code_oa",
    "region_code_oa",
    # The stored region, for region-level outputs on datasets that carry no
    # ``region_code_oa``.
    "region",
    # The survey household a row was copied or cloned from. Disclosure
    # control counts support by this id, never by ``household_id``.
    "source_household_id",
]


class PolicyEngineUK(TaxBenefitModel):
    id: str = "policyengine-uk"
    description: str = "The UK's open-source dynamic tax and benefit microsimulation model maintained by PolicyEngine."


uk_model = PolicyEngineUK()


class PolicyEngineUKLatest(MicrosimulationModelVersion):
    country_code = "uk"
    package_name = "policyengine-uk"
    group_entities = UK_GROUP_ENTITIES

    model: TaxBenefitModel = uk_model
    version: str = None
    created_at: datetime.datetime = None

    entity_variables: dict[str, list[str]] = {
        "person": [
            # IDs and weights
            "person_id",
            "benunit_id",
            "household_id",
            "person_weight",
            # Demographics
            "age",
            "gender",
            "is_male",
            "is_adult",
            "is_SP_age",
            "is_child",
            # Income
            "employment_income",
            "self_employment_income",
            "pension_income",
            "private_pension_income",
            "savings_interest_income",
            "dividend_income",
            "property_income",
            "total_income",
            "earned_income",
            # Benefits
            "universal_credit",
            "child_benefit",
            "pension_credit",
            "income_support",
            "working_tax_credit",
            "child_tax_credit",
            "state_pension",
            # Tax
            "income_tax",
            "national_insurance",
            "ni_employer",
        ],
        "benunit": [
            # IDs and weights
            "benunit_id",
            "benunit_weight",
            # Structure
            "family_type",
            # Income and benefits
            "universal_credit",
            "child_benefit",
            "pension_credit",
            "income_support",
            "tax_credits",
            "working_tax_credit",
            "child_tax_credit",
        ],
        "household": [
            # IDs and weights
            "household_id",
            "household_weight",
            "household_count_people",
            # Income measures
            "household_net_income",
            "household_income_decile",
            "household_wealth_decile",
            "hbai_household_net_income",
            "equiv_hbai_household_net_income",
            "household_market_income",
            "household_gross_income",
            # Benefits and tax
            "household_benefits",
            "household_tax",
            "vat",
            "fuel_duty",
            # Housing
            "rent",
            "council_tax",
            "tenure_type",
            # Poverty measures
            "in_poverty_bhc",
            "in_poverty_ahc",
            "in_relative_poverty_bhc",
            "in_relative_poverty_ahc",
        ],
    }

    # --- Hooks -----------------------------------------------------------
    @classmethod
    def _get_runtime_data_build_metadata(cls) -> dict[str, Optional[str]]:
        try:
            from policyengine_uk.build_metadata import get_data_build_metadata
        except ModuleNotFoundError as exc:
            if exc.name != "policyengine_uk.build_metadata":
                raise
            return {}
        return get_data_build_metadata() or {}

    def _load_system(self):
        from policyengine_uk.system import system

        return system

    def _load_region_registry(self):
        from policyengine.countries.uk.regions import uk_region_registry

        return uk_region_registry

    @property
    def _dataset_class(self):
        return PolicyEngineUKDataset

    # --- run -------------------------------------------------------------
    def run(self, simulation: "Simulation") -> "Simulation":
        from policyengine_uk import Microsimulation

        from policyengine.tax_benefit_models.uk import capital_gains_responses
        from policyengine.utils.parametric_reforms import (
            build_reform_dict,
            merge_reform_dicts,
            simulation_modifier_from_parameter_values,
        )

        assert isinstance(simulation.dataset, PolicyEngineUKDataset)

        dataset = simulation.dataset
        # Load from disk only when the caller did not already supply data.
        # An unconditional reload discards caller-provided in-memory data
        # and forced construction to persist datasets to disk (see the
        # autosave removal in datasets.py).
        if dataset.data is None:
            dataset.load()

        # Apply regional scoping if specified
        if simulation.scoping_strategy:
            from policyengine.core.scoping_strategy import (
                RegionGroupStrategy,
                RowFilterStrategy,
                scoping_requested_columns,
            )
            from policyengine.utils.entity_utils import filter_dataset_by_household_ids

            orig_entity_data = dataset.data.entity_data
            if isinstance(
                simulation.scoping_strategy, (RowFilterStrategy, RegionGroupStrategy)
            ):
                requested_cols = scoping_requested_columns(simulation.scoping_strategy)
                entity_data_for_scoping = orig_entity_data
                hh_for_scoping = orig_entity_data.get("household")
                if hh_for_scoping is not None and len(hh_for_scoping) > 0:
                    from microcosm.geo import GeographyConflictError
                    from microcosm.geo.countries.uk import (
                        UK_COLUMN_ALIASES,
                        UK_LEGACY_LOCAL_AUTHORITY_ABOLITION_YEAR,
                    )

                    from policyengine.geography import _get_country_resolver

                    def _clean_oa_col(df_hh: pd.DataFrame) -> list[str]:
                        if "oa_code" not in df_hh.columns:
                            return [""] * len(df_hh)
                        out_oas: list[str] = []
                        for v in df_hh["oa_code"].to_numpy().tolist():
                            if pd.isna(v):
                                out_oas.append("")
                            else:
                                s = (
                                    v.decode("utf-8")
                                    if isinstance(v, bytes)
                                    else str(v)
                                ).strip()
                                out_oas.append(
                                    "" if s.upper() == "UNKNOWN" else s.upper()
                                )
                        return out_oas

                    uk_all_geo_cols = set(UK_COLUMN_ALIASES.keys()) | {
                        "region",
                        "region_name",
                        "region_code",
                        "region_code_oa",
                        "country",
                        "local_authority",
                        "local_authority_code",
                        "la_code",
                        "la_code_oa",
                        "constituency_code",
                        "constituency_code_oa",
                        "constituency",
                        "parliamentary_constituency",
                        "parliamentary_constituency_code",
                        "brma",
                        "lsoa_code",
                        "msoa_code",
                        "ward_code",
                        "itl1_code",
                        "itl2_code",
                        "itl3_code",
                    }
                    uk_all_geo_cols.discard("oa_code")
                    legacy_cols_check = [
                        c for c in hh_for_scoping.columns if c in uk_all_geo_cols
                    ]

                    oa_list = _clean_oa_col(hh_for_scoping)
                    uk_resolver = _get_country_resolver("uk")
                    # Carry observed-year OAs into target-year rows whose oa_code is blank,
                    # matching policyengine-uk's multi-year dataset carry/move rules.
                    if (
                        any(o == "" for o in oa_list)
                        and dataset.data_year is not None
                        and int(dataset.data_year) != int(dataset.year)
                        and dataset.data_year_data is not None
                    ):
                        obs_hh = pd.DataFrame(dataset.data_year_data.household)
                        if (
                            "oa_code" in obs_hh.columns
                            and "household_id" in obs_hh.columns
                            and "household_id" in hh_for_scoping.columns
                        ):
                            obs_by_id = obs_hh.set_index("household_id", drop=False)
                            sim_ids = hh_for_scoping["household_id"].to_numpy().tolist()
                            obs_oas = _clean_oa_col(obs_hh)
                            obs_oa_map = dict(
                                zip(obs_hh["household_id"].to_numpy().tolist(), obs_oas)
                            )
                            for row_idx, hh_id in enumerate(sim_ids):
                                if oa_list[row_idx]:
                                    continue
                                obs_oa = obs_oa_map.get(hh_id, "")
                                if not obs_oa:
                                    continue
                                moved = False
                                obs_row = (
                                    obs_by_id.loc[hh_id]
                                    if hh_id in obs_by_id.index
                                    else None
                                )
                                for c in legacy_cols_check:
                                    cur_v = hh_for_scoping[c].iloc[row_idx]
                                    if pd.isna(cur_v):
                                        continue
                                    cur_s = (
                                        cur_v.decode("utf-8")
                                        if isinstance(cur_v, bytes)
                                        else str(cur_v)
                                    ).strip()
                                    if not cur_s or cur_s.upper() == "UNKNOWN":
                                        continue
                                    if obs_row is not None and c in obs_hh.columns:
                                        obs_v = obs_row[c]
                                        if not pd.isna(obs_v):
                                            obs_s = (
                                                obs_v.decode("utf-8")
                                                if isinstance(obs_v, bytes)
                                                else str(obs_v)
                                            ).strip()
                                            if cur_s.upper() == obs_s.upper():
                                                continue
                                    try:
                                        uk_resolver.resolve(
                                            {"oa_code": obs_oa, c: cur_s}
                                        )
                                    except GeographyConflictError:
                                        moved = True
                                        break
                                if not moved:
                                    oa_list[row_idx] = obs_oa

                    oa_vals = np.array(oa_list, dtype=str)
                    oa_attrs = uk_resolver.lookup(oa_vals)
                    matched_mask = oa_attrs.matched.copy()
                    uk_derived_cols = uk_all_geo_cols | {"oa_code"}
                    # Resolve unmatched/legacy-only rows (e.g. genuine legacy moves or
                    # datasets without oa_code) so filters see derived UK columns.
                    if (not matched_mask.all()) and bool(
                        requested_cols & uk_derived_cols
                    ):
                        filled_any = False
                        for row_idx in range(len(hh_for_scoping)):
                            if matched_mask[row_idx]:
                                continue
                            row_c: dict[str, object] = {}
                            for c in legacy_cols_check:
                                raw_v = hh_for_scoping[c].iloc[row_idx]
                                if pd.isna(raw_v):
                                    continue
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
                                    res = uk_resolver.resolve(row_c)
                                    if res.anchor:
                                        oa_list[row_idx] = str(res.anchor).upper()
                                        filled_any = True
                                except GeographyConflictError:
                                    pass
                        if filled_any:
                            oa_vals = np.array(oa_list, dtype=str)
                            oa_attrs = uk_resolver.lookup(oa_vals)
                            matched_mask = oa_attrs.matched

                    if matched_mask.any():
                        hh_reconciled = hh_for_scoping.copy()
                        sim_year = int(dataset.year)
                        valid_la_names: Optional[set[str]] = None
                        try:
                            from policyengine_uk.variables.household.demographic.locations import (
                                LocalAuthority,
                            )

                            valid_la_names = set(LocalAuthority._member_map_.keys())
                        except Exception:
                            valid_la_names = None

                        if (
                            oa_attrs.legacy_local_authority_code is not None
                            and oa_attrs.legacy_local_authority is not None
                        ):
                            la_code_yr = np.array(
                                [
                                    leg_cd
                                    if (
                                        leg_cd
                                        and sim_year
                                        < UK_LEGACY_LOCAL_AUTHORITY_ABOLITION_YEAR.get(
                                            leg_nm, 2023
                                        )
                                    )
                                    else cur_cd
                                    for cur_cd, leg_cd, leg_nm in zip(
                                        oa_attrs.local_authority_code.tolist(),
                                        oa_attrs.legacy_local_authority_code.tolist(),
                                        oa_attrs.legacy_local_authority.tolist(),
                                    )
                                ],
                                dtype=object,
                            )
                            la_name_yr = np.array(
                                [
                                    leg_nm
                                    if (
                                        leg_nm
                                        and sim_year
                                        < UK_LEGACY_LOCAL_AUTHORITY_ABOLITION_YEAR.get(
                                            leg_nm, 2023
                                        )
                                        and (
                                            valid_la_names is None
                                            or leg_nm in valid_la_names
                                        )
                                    )
                                    else cur_nm
                                    for cur_nm, leg_nm in zip(
                                        oa_attrs.local_authority.tolist(),
                                        oa_attrs.legacy_local_authority.tolist(),
                                    )
                                ],
                                dtype=object,
                            )
                        else:
                            la_code_yr = oa_attrs.local_authority_code.astype(object)
                            la_name_yr = oa_attrs.local_authority.astype(object)
                        oa_col_map = {
                            "oa_code": oa_vals.astype(object),
                            "region": oa_attrs.region.astype(object),
                            "country": oa_attrs.country.astype(object),
                            "local_authority": la_name_yr,
                            "local_authority_code": la_code_yr,
                            "la_code_oa": la_code_yr,
                            "constituency_code": oa_attrs.constituency_code.astype(
                                object
                            ),
                            "constituency_code_oa": oa_attrs.constituency_code.astype(
                                object
                            ),
                            "region_code": oa_attrs.region_code.astype(object),
                            "region_code_oa": oa_attrs.region_code.astype(object),
                            "lsoa_code": oa_attrs.lsoa_code.astype(object),
                            "msoa_code": oa_attrs.msoa_code.astype(object),
                            "ward_code": oa_attrs.ward_code.astype(object),
                            "itl1_code": oa_attrs.itl1_code.astype(object),
                            "itl2_code": oa_attrs.itl2_code.astype(object),
                            "itl3_code": oa_attrs.itl3_code.astype(object),
                            "brma": oa_attrs.brma.astype(object),
                        }
                        for col_k, derived_arr in oa_col_map.items():
                            if col_k in hh_reconciled.columns:
                                existing_vals = hh_reconciled[col_k].to_numpy(
                                    dtype=object
                                )
                                hh_reconciled[col_k] = np.where(
                                    matched_mask,
                                    derived_arr,
                                    existing_vals,
                                )
                            elif col_k in requested_cols:
                                hh_reconciled[col_k] = derived_arr
                        entity_data_for_scoping = {
                            **orig_entity_data,
                            "household": hh_reconciled,
                        }
                scoped_filtered = simulation.scoping_strategy.apply(
                    entity_data=entity_data_for_scoping,
                    group_entities=UK_GROUP_ENTITIES,
                    year=dataset.year,
                )
                keep_ids = set(
                    pd.DataFrame(scoped_filtered["household"])["household_id"].values
                )
                scoped_data = filter_dataset_by_household_ids(
                    orig_entity_data,
                    UK_GROUP_ENTITIES,
                    keep_ids,
                )
            else:
                scoped_data = simulation.scoping_strategy.apply(
                    entity_data=orig_entity_data,
                    group_entities=UK_GROUP_ENTITIES,
                    year=dataset.year,
                )
            dataset = PolicyEngineUKDataset(
                id=dataset.id + "_scoped",
                name=dataset.name,
                description=dataset.description,
                # Derived in-memory copy: no filepath, so it can never be
                # persisted back over the shared source file it was filtered
                # from.
                filepath=None,
                year=dataset.year,
                is_output_dataset=dataset.is_output_dataset,
                data=UKYearData(
                    person=scoped_data["person"],
                    benunit=scoped_data["benunit"],
                    household=scoped_data["household"],
                ),
                # The data year's tables stay whole; they are matched to the
                # scoped records by ID when the input is built.
                data_year=dataset.data_year,
                data_year_data=dataset.data_year_data,
            )

        policy = simulation.policy
        dynamic = simulation.dynamic
        policy_modifier = policy.simulation_modifier if policy else None
        dynamic_modifier = dynamic.simulation_modifier if dynamic else None
        # Each object's parameter values come before its modifier, and the
        # policy before the dynamic: policy values, policy modifier, dynamic
        # values, dynamic modifier. A modifier never replaces its object's
        # parameter values (a Policy or Dynamic sum can carry both).
        # Parameter values reach policyengine-uk as a reform dict at
        # construction, which writes them onto the statutory timeline and
        # reprocesses the parameters. The dynamic's values join that reform
        # (merge_reform_dicts puts them last, so they win) unless a policy
        # modifier must run before them; then they are applied after that
        # modifier, to the annualised parameters, as before.
        reform_dict = build_reform_dict(policy)
        late_dynamic_values = None
        if policy_modifier is None:
            reform_dict = merge_reform_dicts(reform_dict, build_reform_dict(dynamic))
        elif dynamic is not None and dynamic.parameter_values:
            late_dynamic_values = dynamic.parameter_values
        # policyengine-uk also builds an internal baseline from the same
        # input, which its formulas read through simulation.baseline.
        # _policyengine_uk_input gives this run fresh tables, so enum
        # encoding cannot mutate the caller's dataset.
        microsim = Microsimulation(
            dataset=_policyengine_uk_input(dataset), reform=reform_dict
        )

        # Each step on the built simulation ends by dropping the values it
        # calculated, so the next step and the output read values calculated
        # from the simulation as that step left it (see _apply_step).
        if policy_modifier is not None:
            _apply_step(policy_modifier, microsim)

        if late_dynamic_values is not None:
            _apply_step(
                simulation_modifier_from_parameter_values(late_dynamic_values),
                microsim,
            )

        if dynamic_modifier is not None:
            _apply_step(dynamic_modifier, microsim)

        # The capital gains realisation response this run applies, read once
        # every reform and modifier has run.
        response_record = capital_gains_responses.build_record(
            microsim,
            simulation.dataset.year,
            capital_gains_responses.simulation_request(simulation),
        )

        data = {
            "person": pd.DataFrame(),
            "benunit": pd.DataFrame(),
            "household": pd.DataFrame(),
        }

        # ``resolve_entity_variables`` merges the bundled defaults
        # with caller-supplied ``simulation.extra_variables``; unknown
        # entity keys or variable names raise with close-match hints.
        for entity, variables in self.resolve_entity_variables(simulation).items():
            for var in variables:
                data[entity][var] = microsim.calculate(
                    var, period=simulation.dataset.year, map_to=entity
                ).values

        household_input_df = pd.DataFrame(dataset.data.household)
        has_oa_spine = "oa_code" in microsim.tax_benefit_system.variables
        uk_passthrough_model_vars = {
            "oa_code": "oa_code",
            "lsoa_code": "lsoa_code",
            "msoa_code": "msoa_code",
            "constituency_code_oa": "constituency_code",
            "la_code_oa": "local_authority_code",
            "region_code_oa": "region_code",
            "region": "region",
        }
        for column in UK_HOUSEHOLD_PASSTHROUGH_COLUMNS:
            if column in household_input_df.columns and column not in data["household"]:
                model_var = uk_passthrough_model_vars.get(column, column)
                if has_oa_spine and model_var in microsim.tax_benefit_system.variables:
                    calc_vals = microsim.calculate(
                        model_var, period=simulation.dataset.year, map_to="household"
                    ).values
                    if hasattr(calc_vals, "decode_to_str"):
                        calc_vals = calc_vals.decode_to_str()
                    data["household"][column] = calc_vals
                else:
                    data["household"][column] = household_input_df[column].values

        data["person"] = MicroDataFrame(data["person"], weights="person_weight")
        data["benunit"] = MicroDataFrame(data["benunit"], weights="benunit_weight")
        data["household"] = MicroDataFrame(
            data["household"], weights="household_weight"
        )

        simulation.output_dataset = PolicyEngineUKDataset(
            id=simulation.id,
            name=dataset.name,
            description=dataset.description,
            filepath=str(_output_dataset_filepath(simulation)),
            year=simulation.dataset.year,
            is_output_dataset=True,
            # The observed year the run anchored on. Saved with the output,
            # it also marks the output as calculated with that anchoring
            # (see ``load()`` in common/model_version.py).
            data_year=(
                dataset.data_year if dataset.data_year is not None else dataset.year
            ),
            data=UKYearData(
                person=data["person"],
                benunit=data["benunit"],
                household=data["household"],
            ),
            metadata={capital_gains_responses.RECORD_KEY: response_record},
        )


def _apply_step(step, microsim) -> None:
    """Run one step that changes a built simulation, then drop what it calculated.

    policyengine-uk keeps each value it calculates. A modifier can calculate
    values and then change what they were calculated from: a parameter, whose
    change refreshes nothing calculated before, or an input it replaces with
    ``set_input``, whose dependants policyengine-core refreshes only on a
    branch. The late dynamic values change parameters that values a policy
    modifier calculated may read. Without the drop, the next step and the
    output would read those values as they were
    (PolicyEngine/policyengine.py#717).

    ``drop_computed_arrays`` keeps every input, including those a modifier
    stored with ``set_input``, and deletes every other value, which is
    calculated again when next read. It runs when the step fails too; the
    failure then ends the run.
    """
    try:
        step(microsim)
    finally:
        microsim.drop_computed_arrays()


def _policyengine_uk_input(dataset: PolicyEngineUKDataset):
    """Build the policyengine-uk dataset a run of ``dataset`` simulates.

    policyengine-uk takes the first year of its dataset as observed data:
    the State Pension formulas split each person's reported State Pension
    against that year's legislated rates and scale the share to the
    simulated year's rates. A dataset projected from an earlier observed
    year (``data_year`` before ``year``) therefore gets the input a direct
    policyengine-uk run on its source builds: the data year's tables
    projected forward by policyengine-uk, with ``dataset.data`` as the
    simulated year. Passing ``dataset.data`` alone would make the simulated
    year the observed year, and the State Pension would follow the CPI
    uprating of its reported amount instead of the triple lock
    (PolicyEngine/policyengine.py#556).

    Any other dataset is passed as observed data for its year, as
    policyengine-uk treats a single-year dataset.
    """
    from policyengine_uk.data import UKMultiYearDataset, UKSingleYearDataset

    year = int(dataset.year)
    # Copies: policyengine-uk encodes enum columns in place on the tables of a
    # multi-year dataset it is given (a single-year dataset is copied when
    # policyengine-uk projects it), which would change the caller's dataset.
    simulated = UKSingleYearDataset(
        person=pd.DataFrame(dataset.data.person).copy(),
        benunit=pd.DataFrame(dataset.data.benunit).copy(),
        household=pd.DataFrame(dataset.data.household).copy(),
        fiscal_year=year,
    )
    if dataset.data_year is None or int(dataset.data_year) >= year:
        return simulated

    from policyengine_uk.data.economic_assumptions import (
        extend_single_year_dataset,
    )
    from policyengine_uk.system import system

    data_year = int(dataset.data_year)
    if dataset.data_year_data is None:
        raise ValueError(
            f"Dataset {dataset.id} for {year} records data year {data_year} "
            "but not its tables, as a simulation output does, so it cannot be "
            "simulated. Run the year file it came from, or set data_year=None "
            f"to treat its tables as observed data for {year}."
        )
    observed_tables = _match_records(
        dataset.data_year_data.entity_data,
        dataset.data.entity_data,
        data_year=data_year,
        year=year,
    )
    # Person and benefit-unit weights are policyengine.py's additions to the
    # tables; a direct run calculates them from household weights. Kept as
    # inputs, the projection would carry them unuprated into the years
    # between the data year and the simulated year.
    for entity, column in (("person", "person_weight"), ("benunit", "benunit_weight")):
        observed_tables[entity] = observed_tables[entity].drop(
            columns=[column], errors="ignore"
        )
    observed = UKSingleYearDataset(**observed_tables, fiscal_year=data_year)
    projected = extend_single_year_dataset(observed, system.parameters)
    if year not in projected.years:
        projected = extend_single_year_dataset(
            observed, system.parameters, end_year=year
        )
    return UKMultiYearDataset(
        datasets=[
            simulated if y == year else projected[y] for y in sorted(projected.years)
        ]
    )


def _match_records(
    observed: dict[str, pd.DataFrame],
    simulated: dict[str, pd.DataFrame],
    *,
    data_year: int,
    year: int,
) -> dict[str, pd.DataFrame]:
    """Return the observed tables for the simulated records, in their order.

    policyengine-uk builds its entities from the first year of a dataset and
    sets each year's inputs by position, so the observed year must hold the
    same records in the same order as the simulated year. Records are
    matched by ID, which carries region scoping (a subset of households)
    over to the observed year.
    """
    matched = {}
    for entity, id_column in UK_ENTITY_ID_COLUMNS.items():
        table = pd.DataFrame(observed[entity])
        ids = pd.Index(table[id_column].to_numpy())
        if not ids.is_unique:
            raise ValueError(
                f"The {data_year} {entity} table repeats {id_column} values, "
                "so its records cannot be matched to the simulated year."
            )
        positions = ids.get_indexer(pd.DataFrame(simulated[entity])[id_column])
        missing = int((positions < 0).sum())
        if missing:
            raise ValueError(
                f"{missing} {entity} record(s) of the {year} tables are not in "
                f"the {data_year} tables they were projected from, so "
                "policyengine-uk has no observed data for them. Keep the data "
                "year's tables in step with `data`, or set data_year=None to "
                f"treat `data` as observed data for {year}."
            )
        matched[entity] = table.iloc[positions].reset_index(drop=True).copy()
    simulated_person = pd.DataFrame(simulated["person"])
    for link in ("person_benunit_id", "person_household_id"):
        if not np.array_equal(
            matched["person"][link].to_numpy(), simulated_person[link].to_numpy()
        ):
            raise ValueError(
                f"People belong to different units ({link}) in the {data_year} "
                f"and {year} tables, so the {year} tables were not projected "
                f"from the {data_year} ones."
            )
    return matched


def managed_microsimulation(
    *,
    dataset: Optional[str] = None,
    allow_unmanaged: bool = False,
    **kwargs,
):
    """Construct a country-package Microsimulation pinned to this bundle.

    By default this enforces the dataset selection from the bundled
    ``policyengine.py`` release manifest. Arbitrary dataset URIs require
    ``allow_unmanaged=True``.
    """

    from policyengine_uk import Microsimulation

    if "dataset" in kwargs:
        raise ValueError(
            "Pass `dataset=` directly to managed_microsimulation, not through "
            "**kwargs, so policyengine.py can enforce the release bundle."
        )

    source = materialize_dataset(
        "uk",
        dataset,
        allow_unmanaged=allow_unmanaged,
    )
    runtime_dataset = source.path
    if "://" not in source.path:
        from policyengine_uk.data.dataset_schema import (
            UKMultiYearDataset,
            UKSingleYearDataset,
        )

        if UKMultiYearDataset.validate_file_path(source.path, False):
            runtime_dataset = UKMultiYearDataset(source.path)
        elif UKSingleYearDataset.validate_file_path(source.path, False):
            runtime_dataset = UKSingleYearDataset(source.path)
    microsim = Microsimulation(dataset=runtime_dataset, **kwargs)
    microsim.policyengine_bundle = dict(uk_latest.release_bundle)
    microsim.policyengine_bundle.update(
        build_runtime_dataset_provenance(
            source.source_uri,
            source.path,
            source.bundle_dataset,
        )
    )
    from policyengine.tax_benefit_models.uk import capital_gains_responses

    # The capital gains realisation response, for each year of the dataset.
    microsim.policyengine_bundle[capital_gains_responses.RECORD_KEY] = (
        capital_gains_responses.managed_records(microsim)
    )
    return microsim


uk_latest = PolicyEngineUKLatest()
