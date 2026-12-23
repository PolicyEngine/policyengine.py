"""Base class for country ``TaxBenefitModelVersion`` implementations.

The US and UK model-version classes share roughly 300 lines of loading logic:
manifest certification, the variable-copy loop over the country ``system``,
the parameter-copy loop, entity-relationship construction, and simple
``save`` / ``load`` passthroughs. Only ``run`` (and the country-specific
``managed_microsimulation`` helper) diverge enough to warrant per-country
implementations.

This module extracts the shared behaviour into ``MicrosimulationModelVersion``.
Country subclasses declare class-level metadata (``country_code``,
``package_name``, ``group_entities``, ``entity_variables``) and override a
handful of thin hooks (``_load_system``, ``_load_region_registry``,
``_dataset_class``, ``run``).
"""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import warnings
from difflib import get_close_matches
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Optional

import h5py
import pandas as pd

from policyengine.core import (
    Entity,
    EnumValue,
    Parameter,
    ParameterNode,
    StaleOutputError,
    TaxBenefitModelVersion,
    Variable,
)
from policyengine.provenance.manifest import (
    certify_data_release_compatibility,
    dataset_logical_name,
    get_release_manifest,
)
from policyengine.utils.entity_utils import build_entity_relationships
from policyengine.utils.parameter_labels import (
    build_scale_lookup,
    generate_label_for_parameter,
)

if TYPE_CHECKING:
    from policyengine.core.simulation import Simulation
    from policyengine.provenance.dataset_materialization import MaterializedDataset


def output_dataset_filepath(simulation: Simulation) -> Path:
    """Destination path for a simulation's output dataset.

    Sits beside the input dataset's file when it has one. An in-memory input
    dataset (``filepath is None``) has no such directory, so fall back to the
    OS temp dir rather than ``Path(None)``.
    """
    input_filepath = getattr(simulation.dataset, "filepath", None)
    parent = (
        Path(input_filepath).parent if input_filepath else Path(tempfile.gettempdir())
    )
    return parent / (simulation.storage_id + ".h5")


def build_runtime_dataset_provenance(
    source_uri: str,
    local_path: str,
    materialized: Optional[MaterializedDataset],
    *,
    logical_name: Optional[str] = None,
) -> dict[str, object]:
    """Return the dataset fields recorded with a managed simulation."""

    provenance: dict[str, object] = {
        "managed_by": "policyengine.py",
        "runtime_dataset": logical_name or dataset_logical_name(source_uri),
        "runtime_dataset_uri": source_uri,
        "runtime_dataset_source": local_path,
    }
    if materialized is not None:
        provenance.update(
            {
                "runtime_dataset_data_package": materialized.data_package_name,
                "runtime_dataset_repo_type": materialized.repo_type,
                "runtime_dataset_revision": materialized.revision,
                "runtime_dataset_sha256": materialized.sha256,
            }
        )
    return provenance


# The value types an EnumValue label may hold.
_ENUM_LABEL_TYPES = (str, int, float, bool, type(None))


def _core_input_flag(core_variable: Any) -> Optional[bool]:
    """Return whether users enter a core variable, or None if core cannot say."""
    is_input_variable = getattr(core_variable, "is_input_variable", None)
    if is_input_variable is None:
        return None
    return bool(is_input_variable())


class MicrosimulationModelVersion(TaxBenefitModelVersion):
    """Shared init / save / load logic for country microsim model versions.

    Subclasses must set the four class attributes below and implement the
    country-specific hooks. ``run`` is intentionally left abstract: its
    country-specific logic (reform application, simulation builder, output
    post-processing) varies enough that a shared skeleton would hide real
    divergences.
    """

    # --- Subclass metadata -------------------------------------------------
    country_code: ClassVar[str] = ""
    """ISO-ish country identifier used by the release manifest ("us"/"uk")."""

    package_name: ClassVar[str] = ""
    """Distribution name used with ``importlib.metadata.version``."""

    group_entities: ClassVar[list[str]] = []
    """Group entities (non-person) for this country, in dataset order."""

    entity_variables: dict[str, list[str]] = {}
    """Variables to materialise per entity when writing output datasets."""

    defer_data_certification: ClassVar[bool] = False
    """US may certify bundled data when selected; other countries stay eager."""

    # --- Construction ------------------------------------------------------
    def __init__(self, **kwargs: Any) -> None:
        if not self.country_code or not self.package_name:
            raise RuntimeError(
                f"{type(self).__name__} must declare country_code and "
                "package_name class attributes"
            )

        manifest = get_release_manifest(self.country_code)
        if kwargs.get("version") is None:
            kwargs["version"] = manifest.model_package.version

        installed_model_version = metadata.version(self.package_name)
        # What this process loads: a receipt refuses a run whose installed
        # versions change afterwards.
        from policyengine.provenance.loaded import record_loaded_versions

        record_loaded_versions((self.package_name, "policyengine-core", "policyengine"))
        if installed_model_version != manifest.model_package.version:
            warnings.warn(
                f"Installed {self.package_name} version "
                f"({installed_model_version}) does not match the bundled "
                "policyengine.py manifest "
                f"({manifest.model_package.version}). Calculations will "
                "run against the installed version, but dataset "
                "compatibility is not guaranteed. To silence this "
                "warning, install the version pinned by the manifest.",
                UserWarning,
                stacklevel=2,
            )

        data_certification = None
        if not self.defer_data_certification:
            model_build_metadata = self._get_runtime_data_build_metadata()
            data_certification = certify_data_release_compatibility(
                self.country_code,
                runtime_model_version=installed_model_version,
                runtime_data_build_fingerprint=model_build_metadata.get(
                    "data_build_fingerprint"
                ),
            )

        super().__init__(**kwargs)
        self.release_manifest = manifest
        self.model_package = manifest.model_package
        self.data_package = manifest.data_package
        self.default_dataset_uri = manifest.default_dataset_uri
        self.data_certification = data_certification
        self.region_registry = self._load_region_registry()
        self.id = f"{self.model.id}@{self.version}"

        system = self._load_system()
        self._populate_entities(system)
        self._populate_variables(system)
        self._populate_parameters(system)

    def require_data_certification(self):
        """Certify the bundled data against the loaded runtime before using it."""
        from policyengine.provenance.loaded import loaded_versions

        installed = metadata.version(self.package_name)
        loaded = loaded_versions().get(self.package_name)
        if loaded is not None and loaded != installed:
            raise ValueError("Installed country version changed after import")
        build = self._get_runtime_data_build_metadata()
        certification = certify_data_release_compatibility(
            self.country_code,
            runtime_model_version=installed,
            runtime_data_build_fingerprint=build.get("data_build_fingerprint"),
        )
        if certification.compatibility_basis == (
            "unverified_data_release_manifest_unavailable"
        ):
            raise ValueError(
                f"Cannot certify the bundled {self.country_code.upper()} data for "
                f"{self.package_name} {installed} without its data release manifest."
            )
        self.data_certification = certification
        return certification

    # --- Hooks ------------------------------------------------------------
    @classmethod
    def _get_runtime_data_build_metadata(cls) -> dict[str, Optional[str]]:
        """Return build metadata from the country package, if available."""
        raise NotImplementedError

    def _load_system(self):
        """Return the country package's ``system`` object."""
        raise NotImplementedError

    def _load_region_registry(self):
        """Return the country's ``RegionRegistry``."""
        raise NotImplementedError

    @property
    def _dataset_class(self):
        """Return the country's ``PolicyEngine{Country}Dataset`` class."""
        raise NotImplementedError

    # --- Shared loading helpers ------------------------------------------
    def _populate_entities(self, system) -> None:
        """Copy the entities and basic inputs the country package declares."""
        self.entities = [
            Entity(
                key=core_entity.key,
                plural=core_entity.plural,
                is_person=bool(core_entity.is_person),
            )
            for core_entity in system.entities
        ]
        self.basic_inputs = list(getattr(system, "basic_inputs", None) or [])

    def _populate_variables(self, system) -> None:
        from policyengine_core.enums import Enum
        from policyengine_core.parameters.operations.get_parameter import (
            get_parameter,
        )

        for var_obj in system.variables.values():
            default_val = var_obj.default_value
            if var_obj.value_type is Enum:
                default_val = default_val.name
            elif var_obj.value_type is datetime.date:
                default_val = default_val.isoformat()

            variable = Variable(
                id=self.id + "-" + var_obj.name,
                name=var_obj.name,
                label=getattr(var_obj, "label", None),
                tax_benefit_model_version=self,
                entity=var_obj.entity.key,
                description=var_obj.documentation,
                data_type=(
                    var_obj.value_type if var_obj.value_type is not Enum else str
                ),
                default_value=default_val,
                value_type=var_obj.value_type,
                definition_period=getattr(var_obj, "definition_period", None),
                unit=getattr(var_obj, "unit", None),
                quantity_type=getattr(var_obj, "quantity_type", None),
                reference=getattr(var_obj, "reference", None),
                defined_for=getattr(var_obj, "defined_for", None),
                min_value=getattr(var_obj, "min_value", None),
                max_value=getattr(var_obj, "max_value", None),
                is_period_size_independent=getattr(
                    var_obj, "is_period_size_independent", None
                ),
                metadata=getattr(var_obj, "metadata", None) or {},
                is_input_variable=_core_input_flag(var_obj),
                hidden_input=getattr(var_obj, "hidden_input", None),
                module_name=getattr(var_obj, "module_name", None),
            )
            if (
                hasattr(var_obj, "possible_values")
                and var_obj.possible_values is not None
            ):
                variable.possible_values = list(
                    map(
                        lambda x: x.name,
                        var_obj.possible_values._value2member_map_.values(),
                    )
                )
                members = list(var_obj.possible_values)
                # A label is a scalar. A model whose members declare any
                # other value still loads, without labels.
                if all(
                    isinstance(member.value, _ENUM_LABEL_TYPES) for member in members
                ):
                    variable.enum_values = [
                        EnumValue(value=member.name, label=member.value)
                        for member in members
                    ]
            # Resolve parameter-path adds/subtracts to concrete lists so
            # consumers always see list[str], and record the path itself,
            # since the parameter's list can differ in other years.
            for attr in ("adds", "subtracts"):
                value = getattr(var_obj, attr, None)
                if value is None:
                    continue
                if isinstance(value, str):
                    setattr(variable, f"{attr}_parameter_path", value)
                    try:
                        param = get_parameter(system.parameters, value)
                        setattr(variable, attr, list(param("2025-01-01")))
                    except Exception:
                        setattr(variable, attr, None)
                else:
                    setattr(variable, attr, value)
            self.add_variable(variable)

    def _populate_parameters(self, system) -> None:
        from policyengine_core.parameters import Parameter as CoreParameter
        from policyengine_core.parameters import ParameterNode as CoreParameterNode
        from policyengine_core.parameters import ParameterScale as CoreParameterScale

        scale_lookup = build_scale_lookup(system)

        for param_node in system.parameters.get_descendants():
            if isinstance(param_node, CoreParameter):
                parameter = Parameter(
                    id=self.id + "-" + param_node.name,
                    name=param_node.name,
                    label=generate_label_for_parameter(
                        param_node, system, scale_lookup
                    ),
                    tax_benefit_model_version=self,
                    description=param_node.description,
                    data_type=type(param_node(2025)),
                    unit=param_node.metadata.get("unit"),
                    period=param_node.metadata.get("period"),
                    economy=bool(param_node.metadata.get("economy", True)),
                    household=bool(param_node.metadata.get("household", True)),
                    _core_param=param_node,
                )
                self.add_parameter(parameter)
            elif isinstance(param_node, CoreParameterScale):
                # A bracket schedule is not a core ParameterNode, but it groups
                # its brackets (``name[0]``, ``name[1]``, ...) as a node does.
                if not param_node.brackets:
                    continue
                schedule = ParameterNode(
                    id=self.id + "-" + param_node.name,
                    name=param_node.name,
                    label=param_node.metadata.get("label"),
                    description=param_node.description,
                    tax_benefit_model_version=self,
                )
                self.add_parameter_node(schedule)
            elif isinstance(param_node, CoreParameterNode):
                if not param_node.children:
                    continue
                node = ParameterNode(
                    id=self.id + "-" + param_node.name,
                    name=param_node.name,
                    label=param_node.metadata.get("label"),
                    description=param_node.description,
                    tax_benefit_model_version=self,
                )
                self.add_parameter_node(node)

    # --- Shared run-surface helpers --------------------------------------
    def _build_entity_relationships(self, dataset) -> pd.DataFrame:
        """Build a DataFrame mapping each person to their containing entities."""
        person_data = pd.DataFrame(dataset.data.person)
        return build_entity_relationships(person_data, self.group_entities)

    def resolve_entity_variables(
        self,
        simulation: Simulation,
    ) -> dict[str, list[str]]:
        """Merge :attr:`entity_variables` with ``simulation.extra_variables``.

        Returned dict has one key per known entity, value being the
        union of the bundled defaults and the caller's extras, with
        duplicates removed and original order preserved (defaults
        first, extras appended).

        Raises ``ValueError`` with close-match suggestions if the
        caller passes an unknown entity key or a variable name that
        does not resolve on the tax-benefit system's variable
        registry.
        """
        extras = dict(simulation.extra_variables or {})
        known_entities = set(self.entity_variables)
        unknown_entities = [e for e in extras if e not in known_entities]
        if unknown_entities:
            lines = [
                f"Simulation.extra_variables contains entity keys not "
                f"defined on {self.model.id} {self.version}:"
            ]
            for entity in unknown_entities:
                suggestions = get_close_matches(
                    entity, sorted(known_entities), n=1, cutoff=0.7
                )
                hint = f" (did you mean '{suggestions[0]}'?)" if suggestions else ""
                lines.append(f"  - '{entity}'{hint}")
            raise ValueError("\n".join(lines))

        known_variables = set(self.variables_by_name)
        unknown_variables: list[tuple[str, str]] = []
        for entity, names in extras.items():
            for name in names:
                if name not in known_variables:
                    unknown_variables.append((entity, name))
        if unknown_variables:
            lines = [
                f"Simulation.extra_variables contains variable names not "
                f"defined on {self.model.id} {self.version}:"
            ]
            for entity, name in unknown_variables:
                suggestions = get_close_matches(
                    name, sorted(known_variables), n=1, cutoff=0.7
                )
                hint = f" (did you mean '{suggestions[0]}'?)" if suggestions else ""
                lines.append(f"  - '{name}' (on '{entity}'){hint}")
            raise ValueError("\n".join(lines))

        resolved: dict[str, list[str]] = {}
        for entity, defaults in self.entity_variables.items():
            seen: set[str] = set()
            merged: list[str] = []
            for var in list(defaults) + list(extras.get(entity, [])):
                if var not in seen:
                    seen.add(var)
                    merged.append(var)
            resolved[entity] = merged
        return resolved

    def _output_cache_identity(
        self, simulation: Simulation, recorded: Optional[dict] = None
    ) -> dict:
        raise NotImplementedError

    def save(self, simulation: Simulation) -> None:
        """Persist the simulation's output dataset to its bundled filepath."""
        if simulation.output_dataset is None:
            raise ValueError(
                "Simulation.save() called with no output_dataset. Run "
                "simulation.run() or simulation.ensure() first so there is "
                "something to persist."
            )
        serialized_spm = None
        if self.country_code == "us":
            from policyengine.core.spm import SPMProvenance
            from policyengine.tax_benefit_models.us.legacy_inputs import (
                RENAMES_RECORD_KEY,
            )

            receipt = SPMProvenance.model_validate(simulation.spm_provenance())
            if (
                simulation.output_dataset.metadata.get("spm_config")
                != simulation.spm_config
            ):
                raise ValueError(
                    "SPM settings changed since this output was calculated; run again before saving"
                )
            # ``PolicyEngineUSDataset.save()`` writes this record into the
            # file, and ``load()`` refuses an output without it.
            renames = (getattr(simulation.output_dataset, "metadata", None) or {}).get(
                RENAMES_RECORD_KEY
            )
            if renames is None:
                raise ValueError(
                    "This US output does not record which renamed stored "
                    "inputs were mapped when it was calculated; run again "
                    "before saving"
                )
            annual_sources = getattr(simulation.dataset, "metadata", {}).get(
                "annual_input_sources"
            )
            if (
                simulation.output_dataset.metadata.get("annual_input_sources")
                != annual_sources
            ):
                raise ValueError(
                    "Annual input pins changed since this output was calculated; run again before saving"
                )
            identity = simulation.output_dataset.metadata.get("output_identity")
            if identity != self._output_cache_identity(simulation, identity):
                raise ValueError(
                    "US simulation request, inputs or runtime changed; run again before saving"
                )
            serialized_spm = json.dumps(
                {
                    "config": simulation.spm_config,
                    "provenance": receipt.model_dump(mode="json"),
                    "output_identity": identity,
                    **(
                        {"annual_input_sources": annual_sources}
                        if annual_sources
                        else {}
                    ),
                },
                sort_keys=True,
            )
        if self.country_code == "uk":
            from policyengine.tax_benefit_models.uk.capital_gains_responses import (
                RECORD_KEY,
                simulation_request,
            )

            # ``PolicyEngineUKDataset.save()`` writes the record into the
            # file, and ``load()`` refuses an output without it.
            record = (getattr(simulation.output_dataset, "metadata", None) or {}).get(
                RECORD_KEY
            )
            if record is None:
                raise ValueError(
                    "This UK output does not record the capital gains "
                    "realisation response it was calculated under; run again "
                    "before saving"
                )
            if record["request"]["digest"] != simulation_request(simulation)["digest"]:
                raise ValueError(
                    "Capital gains response settings changed since this output "
                    "was calculated; run again before saving"
                )
        if serialized_spm is None:
            simulation.output_dataset.save()
        else:
            destination = Path(simulation.output_dataset.filepath)
            destination.parent.mkdir(parents=True, exist_ok=True)
            # Publish the tables and their identity together.
            with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
                temporary = Path(directory) / destination.name
                output = simulation.output_dataset.model_copy(
                    update={"filepath": str(temporary)}
                )
                output.save()
                with h5py.File(temporary, "a") as stream:
                    stream.create_dataset(
                        "policyengine_spm",
                        data=serialized_spm,
                        dtype=h5py.string_dtype("utf-8"),
                    )
                temporary.replace(destination)

    def load(self, simulation: Simulation) -> None:
        """Rehydrate the simulation's output dataset from disk.

        Filesystem ``ctime``/``mtime`` on the output file are mirrored onto
        ``simulation.created_at`` / ``updated_at`` on load. These fields
        are not written back on ``save()``, so they're filesystem
        approximations, not a true round-trip of the original timestamps.
        """
        filepath = str(output_dataset_filepath(simulation))

        receipt = None
        if self.country_code == "us":
            before = Path(filepath).stat()
            from policyengine.core.spm import SPMProvenance
            from policyengine.tax_benefit_models.us.legacy_inputs import (
                RENAMES_RECORD_KEY,
                read_renames_record,
            )
            from policyengine.tax_benefit_models.us.legacy_spm import (
                RECORD_KEY as LEGACY_SPM_RECORD_KEY,
            )
            from policyengine.tax_benefit_models.us.legacy_spm import (
                expected_profile_for_dataset,
                read_record_value,
                record_problem,
            )

            with h5py.File(filepath, "r") as stream:
                raw = (
                    stream["policyengine_spm"].asstr()[()]
                    if "policyengine_spm" in stream
                    else None
                )
            recorded_renames = read_renames_record(filepath)
            if raw is None:
                raise StaleOutputError(
                    "Saved US simulation has no SPM configuration or receipt"
                )
            recorded = json.loads(raw)
            if recorded["config"] != simulation.spm_config:
                raise StaleOutputError(
                    "Saved US simulation uses different SPM settings"
                )
            annual_sources = getattr(simulation.dataset, "metadata", {}).get(
                "annual_input_sources"
            )
            if recorded.get("annual_input_sources") != annual_sources:
                raise StaleOutputError(
                    "Saved US simulation uses different annual input pins"
                )
            from policyengine.tax_benefit_models.us.datasets import (
                _annual_history_problem,
            )

            # A fresh run would refuse these inputs, so no saved output serves them.
            annual_problem = _annual_history_problem(simulation.dataset)
            if annual_problem is not None:
                raise StaleOutputError(
                    f"Saved US simulation cannot be reused: {annual_problem}"
                )
            receipt = SPMProvenance.model_validate(recorded["provenance"])
            # Outputs saved before stored inputs were mapped onto renamed
            # live inputs were calculated without them (for example with
            # every WIC-eligible person taking WIC up), so they are not
            # reused. ``Simulation.ensure()`` runs such a simulation again.
            if recorded_renames is None:
                raise StaleOutputError(
                    "Saved US simulation predates the mapping of renamed "
                    "stored inputs (it has no record of them); run it again"
                )
            # BACKWARD COMPATIBILITY (#597, #598): an output is reused only
            # under exactly the legacy SPM declarations its input needs.
            recorded_legacy_spm = read_record_value(filepath)
            legacy_problem = record_problem(
                recorded_legacy_spm, expected_profile_for_dataset(simulation.dataset)
            )
            if legacy_problem is not None:
                raise StaleOutputError(
                    f"Saved US simulation output is out of date: {legacy_problem}; "
                    "run it again"
                )

            identity = recorded.get("output_identity")
            if identity != self._output_cache_identity(simulation, identity):
                raise StaleOutputError(
                    "Saved US simulation has a missing or different input or runtime identity"
                )

        if self.country_code == "uk":
            from policyengine.tax_benefit_models.uk.datasets import (
                _year_file_records_data_year,
            )

            # UK outputs saved before runs anchored on the observed data year
            # (PolicyEngine/policyengine.py#556) took a projected year as
            # observed and uprated the State Pension by CPI, so they are not
            # reused. ``Simulation.ensure()`` runs such a simulation again.
            if not _year_file_records_data_year(Path(filepath)):
                raise StaleOutputError(
                    "Saved UK simulation predates anchoring on the observed "
                    "data year (it records none); run it again"
                )
            from policyengine.tax_benefit_models.uk.capital_gains_responses import (
                read_record,
                saved_record_problem,
                simulation_request,
            )

            # An output is reused only under the capital gains realisation
            # response it was calculated with: the same policyengine-uk
            # release (whose default may differ from another's) and the same
            # explicit settings.
            with pd.HDFStore(filepath, mode="r") as store:
                response_record = read_record(store)
            problem = saved_record_problem(
                response_record, simulation_request(simulation)
            )
            if problem is not None:
                raise StaleOutputError(
                    f"Saved UK simulation output is out of date: {problem}; "
                    "run it again"
                )

        output_dataset = self._dataset_class(
            id=simulation.id,
            name=simulation.dataset.name,
            description=simulation.dataset.description,
            filepath=filepath,
            year=simulation.dataset.year,
            is_output_dataset=True,
        )
        if self.country_code == "us":
            after = Path(filepath).stat()
            if (
                not os.path.samestat(before, after)
                or before.st_mtime_ns != after.st_mtime_ns
            ):
                raise StaleOutputError("Saved US simulation changed during loading")

        simulation.output_dataset = output_dataset
        if self.country_code == "us":
            from policyengine.core.spm import SPMSelection

            simulation.spm_receipt = receipt
            simulation.spm = SPMSelection.model_validate(recorded["config"])
            simulation.output_dataset.metadata.update(
                {
                    "spm_config": recorded["config"],
                    RENAMES_RECORD_KEY: recorded_renames,
                    "output_identity": recorded["output_identity"],
                }
            )
            if isinstance(recorded_legacy_spm, dict):
                simulation.output_dataset.metadata[LEGACY_SPM_RECORD_KEY] = (
                    recorded_legacy_spm
                )
            if recorded.get("annual_input_sources"):
                simulation.output_dataset.metadata["annual_input_sources"] = recorded[
                    "annual_input_sources"
                ]
        if self.country_code == "uk":
            from policyengine.tax_benefit_models.uk.capital_gains_responses import (
                RECORD_KEY,
            )

            simulation.output_dataset.metadata[RECORD_KEY] = response_record

        if os.path.exists(filepath):
            simulation.created_at = datetime.datetime.fromtimestamp(
                os.path.getctime(filepath)
            )
            simulation.updated_at = datetime.datetime.fromtimestamp(
                os.path.getmtime(filepath)
            )
