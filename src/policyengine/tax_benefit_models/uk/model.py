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

        pre_matched_observed = None
        # Apply regional scoping if specified
        if simulation.scoping_strategy:
            from policyengine.core.scoping_strategy import (
                RegionGroupStrategy,
                RowFilterStrategy,
                scoping_requested_columns,
            )
            from policyengine.utils.entity_utils import (
                _filter_dataset_by_household_ids_with_indices,
                _match_id_positions,
            )

            orig_entity_data = dataset.data.entity_data
            full_matched_obs = None
            if (
                dataset.data_year is not None
                and int(dataset.data_year) < int(dataset.year)
                and dataset.data_year_data is not None
            ):
                # Validate and align observed tables against the FULL unscoped
                # simulated tables BEFORE scoping so sibling rows are never lost
                # (preventing false rejections on valid ID drift and preventing
                # false acceptance of swapped memberships).
                full_matched_obs = _match_records(
                    dataset.data_year_data.entity_data,
                    orig_entity_data,
                    data_year=int(dataset.data_year),
                    year=int(dataset.year),
                )
            kept_indices_by_entity = None
            if isinstance(
                simulation.scoping_strategy, (RowFilterStrategy, RegionGroupStrategy)
            ):
                requested_cols = scoping_requested_columns(simulation.scoping_strategy)
                entity_data_for_scoping = orig_entity_data
                strategy_for_scoping = simulation.scoping_strategy
                hh_for_scoping = orig_entity_data.get("household")
                if hh_for_scoping is not None and len(hh_for_scoping) > 0:
                    try:
                        from policyengine_uk.utils.oa_resolver import (
                            reconcile_uk_household_frame_for_scoping,
                        )
                    except ImportError:
                        reconcile_uk_household_frame_for_scoping = None

                    if reconcile_uk_household_frame_for_scoping is not None:
                        obs_hh_df = (
                            pd.DataFrame(dataset.data_year_data.household)
                            if (
                                dataset.data_year is not None
                                and int(dataset.data_year) != int(dataset.year)
                                and dataset.data_year_data is not None
                            )
                            else None
                        )
                        from policyengine_uk.system import system as uk_system

                        from policyengine.core.scoping_strategy import (
                            normalize_enum_scoping_inputs,
                        )

                        hh_reconciled = reconcile_uk_household_frame_for_scoping(
                            hh_for_scoping,
                            int(dataset.year),
                            requested_cols,
                            obs_hh_df=obs_hh_df,
                            obs_year=dataset.data_year,
                        )
                        strategy_for_scoping, hh_reconciled = (
                            normalize_enum_scoping_inputs(
                                simulation.scoping_strategy,
                                hh_reconciled,
                                uk_system.variables,
                                column_aliases={"region_name": "region"},
                            )
                        )
                        entity_data_for_scoping = {
                            **orig_entity_data,
                            "household": hh_reconciled,
                        }
                scoped_filtered = strategy_for_scoping.apply(
                    entity_data=entity_data_for_scoping,
                    group_entities=UK_GROUP_ENTITIES,
                    year=dataset.year,
                )
                keep_ids = set(
                    pd.DataFrame(scoped_filtered["household"])["household_id"].values
                )
                scoped_data, kept_indices_by_entity = (
                    _filter_dataset_by_household_ids_with_indices(
                        orig_entity_data,
                        UK_GROUP_ENTITIES,
                        keep_ids,
                    )
                )
            else:
                scoped_data = simulation.scoping_strategy.apply(
                    entity_data=orig_entity_data,
                    group_entities=UK_GROUP_ENTITIES,
                    year=dataset.year,
                )
            if full_matched_obs is not None:
                if kept_indices_by_entity is not None:
                    pre_matched_observed = {
                        entity: full_matched_obs[entity]
                        .iloc[kept_indices_by_entity[entity]]
                        .reset_index(drop=True)
                        .copy()
                        for entity in UK_ENTITY_ID_COLUMNS
                    }
                else:
                    sliced_obs = {}
                    all_ok = True
                    for entity, id_col in UK_ENTITY_ID_COLUMNS.items():
                        orig_ids = (
                            pd.DataFrame(orig_entity_data[entity])[id_col]
                            .to_numpy()
                            .tolist()
                        )
                        sc_ids = (
                            pd.DataFrame(scoped_data[entity])[id_col]
                            .to_numpy()
                            .tolist()
                        )
                        pos = _match_id_positions(orig_ids, sc_ids)
                        if (pos >= 0).all():
                            sliced_obs[entity] = (
                                full_matched_obs[entity]
                                .iloc[pos]
                                .reset_index(drop=True)
                                .copy()
                            )
                        else:
                            all_ok = False
                            break
                    if all_ok:
                        pre_matched_observed = sliced_obs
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
                metadata=dict(dataset.metadata),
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
            dataset=_policyengine_uk_input(
                dataset, pre_matched_observed=pre_matched_observed
            ),
            reform=reform_dict,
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


def _policyengine_uk_input(
    dataset: PolicyEngineUKDataset,
    *,
    pre_matched_observed: Optional[dict[str, pd.DataFrame]] = None,
):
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
    sim_kwargs = {}
    if "isa_income_contract" in dataset.metadata:
        sim_kwargs["isa_income_contract"] = dict(
            dataset.metadata["isa_income_contract"]
        )
    simulated = UKSingleYearDataset(
        person=pd.DataFrame(dataset.data.person).copy(),
        benunit=pd.DataFrame(dataset.data.benunit).copy(),
        household=pd.DataFrame(dataset.data.household).copy(),
        fiscal_year=year,
        **sim_kwargs,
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
    observed_tables = (
        {entity: df.copy() for entity, df in pre_matched_observed.items()}
        if pre_matched_observed is not None
        else _match_records(
            dataset.data_year_data.entity_data,
            dataset.data.entity_data,
            data_year=data_year,
            year=year,
        )
    )
    # Person and benefit-unit weights are policyengine.py's additions to the
    # tables; a direct run calculates them from household weights. Kept as
    # inputs, the projection would carry them unuprated into the years
    # between the data year and the simulated year.
    for entity, column in (("person", "person_weight"), ("benunit", "benunit_weight")):
        observed_tables[entity] = observed_tables[entity].drop(
            columns=[column], errors="ignore"
        )
    obs_kwargs = {}
    obs_isa_contract = dataset.metadata.get(
        "data_year_isa_income_contract",
        dataset.metadata.get("isa_income_contract"),
    )
    if obs_isa_contract is not None:
        obs_kwargs["isa_income_contract"] = dict(obs_isa_contract)
    observed = UKSingleYearDataset(
        **observed_tables, fiscal_year=data_year, **obs_kwargs
    )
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
    from policyengine.utils.entity_utils import (
        _match_id_positions,
        _normalize_id_key,
    )

    entity_order = [
        ("person", UK_ENTITY_ID_COLUMNS["person"]),
        *[(e, col) for e, col in UK_ENTITY_ID_COLUMNS.items() if e != "person"],
    ]
    simulated_person = pd.DataFrame(simulated["person"])
    for entity, id_column in entity_order:
        table = pd.DataFrame(observed[entity])
        ids = pd.Index(table[id_column].to_numpy())
        if not ids.is_unique:
            raise ValueError(
                f"The {data_year} {entity} table repeats {id_column} values, "
                "so its records cannot be matched to the simulated year."
            )
        obs_id_list = table[id_column].to_numpy().tolist()
        sim_id_list = pd.DataFrame(simulated[entity])[id_column].to_numpy().tolist()
        positions = _match_id_positions(obs_id_list, sim_id_list)
        if entity != "person" and (positions < 0).any() and "person" in matched:
            link_col = f"person_{entity}_id"
            if (
                link_col in matched["person"].columns
                and link_col in simulated_person.columns
            ):
                obs_link_pos = _match_id_positions(
                    obs_id_list,
                    matched["person"][link_col].to_numpy().tolist(),
                    many_to_one=True,
                )
                sim_link_pos = _match_id_positions(
                    sim_id_list,
                    simulated_person[link_col].to_numpy().tolist(),
                    many_to_one=True,
                )
                used_obs = set(positions[positions >= 0].tolist())
                proposed: dict[int, int] = {}
                for sim_idx in range(len(sim_id_list)):
                    if positions[sim_idx] >= 0:
                        continue
                    sim_norm = _normalize_id_key(sim_id_list[sim_idx])
                    cand_obs: set[int] = set()
                    for p_i, s_pos in enumerate(sim_link_pos.tolist()):
                        if s_pos == sim_idx:
                            o_pos = int(obs_link_pos[p_i])
                            if o_pos >= 0:
                                cand_obs.add(o_pos)
                    if len(cand_obs) == 1:
                        only_obs = next(iter(cand_obs))
                        if (
                            only_obs not in used_obs
                            and _normalize_id_key(obs_id_list[only_obs]) == sim_norm
                        ):
                            proposed[sim_idx] = only_obs
                obs_claim_counts: dict[int, int] = {}
                for o_pos in proposed.values():
                    obs_claim_counts[o_pos] = obs_claim_counts.get(o_pos, 0) + 1
                for sim_idx, o_pos in proposed.items():
                    if obs_claim_counts[o_pos] == 1:
                        positions[sim_idx] = o_pos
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
    for link, target_entity in (
        ("person_benunit_id", "benunit"),
        ("person_household_id", "household"),
    ):
        id_col = UK_ENTITY_ID_COLUMNS[target_entity]
        obs_link = matched["person"][link].to_numpy().tolist()
        sim_link = simulated_person[link].to_numpy().tolist()
        obs_entity_ids = matched[target_entity][id_col].to_numpy().tolist()
        sim_entity_ids = (
            pd.DataFrame(simulated[target_entity])[id_col].to_numpy().tolist()
        )
        obs_pos = _match_id_positions(obs_entity_ids, obs_link, many_to_one=True)
        sim_pos = _match_id_positions(sim_entity_ids, sim_link, many_to_one=True)
        same_links = (
            (obs_pos >= 0).all()
            and (sim_pos >= 0).all()
            and bool(np.array_equal(obs_pos, sim_pos))
        )
        if not same_links:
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
