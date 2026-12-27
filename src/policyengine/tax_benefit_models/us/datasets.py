import hashlib
import importlib.util
import json
import logging
import math
import os
import tempfile
import warnings
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any, Optional

import h5py
import pandas as pd
from microdf import MicroDataFrame
from pydantic import ConfigDict, Field

from policyengine.core import Dataset, YearData
from policyengine.provenance.dataset_materialization import (
    DatasetSource,
    MaterializedDataset,
    _require_us_data_certification,
    _us_local_dataset_path,
    materialize_dataset,
)
from policyengine.provenance.manifest import (
    _annual_selector_name,
    _artifact_revision,
    _dataset_for_year,
    _dataset_years,
    build_hf_uri,
    dataset_logical_name,
    get_release_manifest,
    resolve_dataset_reference,
)
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)
from policyengine.tax_benefit_models.us.legacy_inputs import (
    _ABSENT as _ABSENT_RECORD,
)
from policyengine.tax_benefit_models.us.legacy_inputs import (
    RENAMES_RECORD_KEY,
    _read_json_dataset,
    apply_legacy_input_renames_to_microsimulation,
    check_yearly_periods,
    pending_legacy_input_renames,
    read_renames_record,
    write_renames_record,
    write_year_file_stamp,
    year_file_stamp,
    year_file_stamp_problem,
)
from policyengine.tax_benefit_models.us.legacy_spm import (
    RECORD_KEY as LEGACY_SPM_RECORD_KEY,
)
from policyengine.tax_benefit_models.us.legacy_spm import (
    LegacySPMDeclarations,
    LegacySPMProfile,
    add_to_year_file_frames,
    derive_from_stored_tables,
    expected_profile,
    legacy_spm_source,
    parse_record,
    read_record_value,
    write_record,
    year_file_problem,
)
from policyengine.utils.hashing import sha256_file

logger = logging.getLogger(__name__)


class USYearData(YearData):
    """Entity-level data for a single year."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    person: MicroDataFrame
    marital_unit: MicroDataFrame
    family: MicroDataFrame
    spm_unit: MicroDataFrame
    tax_unit: MicroDataFrame
    household: MicroDataFrame

    @property
    def entity_data(self) -> dict[str, MicroDataFrame]:
        """Return a dictionary of entity names to their data."""
        return {
            "person": self.person,
            "marital_unit": self.marital_unit,
            "family": self.family,
            "spm_unit": self.spm_unit,
            "tax_unit": self.tax_unit,
            "household": self.household,
        }


class PolicyEngineUSDataset(Dataset):
    """US dataset with multi-year entity-level data."""

    data: Optional[USYearData] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    metadata_filepath: Optional[str] = None

    def model_post_init(self, __context) -> None:
        """Called after Pydantic initialization.

        Constructing with only a ``filepath`` hydrates ``data`` from disk.
        Construction never *writes*: persistence is always explicit via
        ``save()``. Auto-saving on construction (the previous behaviour)
        made an in-memory, region-scoped copy that reused its source's
        ``filepath`` silently truncate the shared dataset file it was
        derived from. See run() in model.py, which now builds scoped
        copies with ``filepath=None``.
        """
        if self.data is None and self.filepath:
            self.load()

    def save(self) -> None:
        """Save dataset to HDF5 file."""
        if not self.filepath:
            raise ValueError(
                "Cannot save a PolicyEngineUSDataset with no filepath. This "
                "is an in-memory dataset (e.g. a region-scoped copy); set "
                "`.filepath` to a destination before calling save()."
            )
        filepath = Path(self.filepath)
        if not filepath.parent.exists():
            filepath.parent.mkdir(parents=True, exist_ok=True)
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                category=pd.errors.PerformanceWarning,
                message=".*PyTables will pickle object types.*",
            )
            with pd.HDFStore(filepath, mode="w") as store:
                store["person"] = pd.DataFrame(self.data.person)
                store["marital_unit"] = pd.DataFrame(self.data.marital_unit)
                store["family"] = pd.DataFrame(self.data.family)
                store["spm_unit"] = pd.DataFrame(self.data.spm_unit)
                store["tax_unit"] = pd.DataFrame(self.data.tax_unit)
                store["household"] = pd.DataFrame(self.data.household)
        # The renamed stored inputs mapped when this data was cut or
        # calculated. Its presence marks a year file or output as written
        # with the mapping (see ``legacy_inputs.RENAMES_H5_DATASET``).
        renames = self.metadata.get(RENAMES_RECORD_KEY)
        if renames is not None:
            write_renames_record(filepath, renames)
        # BACKWARD COMPATIBILITY (#597, #598): the legacy SPM declarations a
        # year file was cut with, or an output calculated with (see
        # ``legacy_spm.record``).
        legacy_spm_record = parse_record(self.metadata.get(LEGACY_SPM_RECORD_KEY))
        if legacy_spm_record is not None:
            write_record(filepath, legacy_spm_record)

    def load(self) -> None:
        """Load dataset from HDF5 file into this instance.

        An annual dataset reads its file only after the checks its loader
        applies (``_validate_annual_hydration``), so one rebuilt from its
        description, or reloaded, uses no tables its loader would refuse.
        """
        path = Path(self.filepath)
        if self.metadata.get("annual_dataset_family"):
            _validate_annual_hydration(path, self.year, self.metadata)
        self.data = _read_us_dataset_file(path, self.year, self.metadata)

    def __repr__(self) -> str:
        if self.data is None:
            return f"<PolicyEngineUSDataset id={self.id} year={self.year} filepath={self.filepath} (not loaded)>"
        else:
            n_people = len(self.data.person)
            n_marital_units = len(self.data.marital_unit)
            n_families = len(self.data.family)
            n_spm_units = len(self.data.spm_unit)
            n_tax_units = len(self.data.tax_unit)
            n_households = len(self.data.household)
            return f"<PolicyEngineUSDataset id={self.id} year={self.year} filepath={self.filepath} people={n_people} marital_units={n_marital_units} families={n_families} spm_units={n_spm_units} tax_units={n_tax_units} households={n_households}>"


def _read_us_dataset_file(path: Path, year: int, metadata: dict) -> USYearData:
    """Read a US dataset file's tables, recording its stored records in ``metadata``.

    Callers check the file first: ``PolicyEngineUSDataset.load()`` for any
    dataset, ``_annual_dataset`` for the annual loader's own build.
    """
    renames = read_renames_record(path)
    if renames is not None:
        metadata[RENAMES_RECORD_KEY] = renames
    # BACKWARD COMPATIBILITY (#597, #598): keep the stored record as it
    # is, readable or not; runs and loaders judge it (``legacy_spm.record``).
    legacy_spm_record = read_record_value(path)
    if isinstance(legacy_spm_record, dict):
        metadata[LEGACY_SPM_RECORD_KEY] = legacy_spm_record
    elif legacy_spm_record is not _ABSENT_RECORD:
        metadata[LEGACY_SPM_RECORD_KEY] = None
    else:
        metadata.pop(LEGACY_SPM_RECORD_KEY, None)
    if _is_policyengine_core_h5(path):
        return _load_policyengine_core_h5(path, year)

    with pd.HDFStore(path, mode="r") as store:
        data = {entity: store[entity] for entity in US_ENTITY_KEYS}
    # Native producer files store calibrated household weights. Project
    # missing weights through membership IDs on these in-memory copies,
    # before constructing MicroDataFrames; the source HDF remains read-only.
    _assign_missing_entity_weights(data)
    return USYearData(
        **{
            entity: MicroDataFrame(frame, weights=f"{entity}_weight")
            for entity, frame in data.items()
        }
    )


US_ENTITY_KEYS = (
    "person",
    "household",
    "tax_unit",
    "spm_unit",
    "family",
    "marital_unit",
)

US_ENTITY_ID_COLUMNS = {entity: f"{entity}_id" for entity in US_ENTITY_KEYS}
US_ENTITY_WEIGHT_COLUMNS = {entity: f"{entity}_weight" for entity in US_ENTITY_KEYS}
US_PERSON_ENTITY_ID_COLUMNS = {
    "household": "person_household_id",
    "tax_unit": "person_tax_unit_id",
    "spm_unit": "person_spm_unit_id",
    "family": "person_family_id",
    "marital_unit": "person_marital_unit_id",
}


def _is_policyengine_core_h5(path: Path) -> bool:
    """Return whether ``path`` uses PolicyEngine core's variable/period H5 layout."""

    try:
        with h5py.File(path, "r") as h5_file:
            node = h5_file.get("person_id")
            return isinstance(node, h5py.Group)
    except OSError:
        return False


def _read_core_h5_period_values(
    h5_file: h5py.File,
    variable_name: str,
    year: int,
) -> Any:
    group = h5_file[variable_name]
    period = str(year)
    if period not in group:
        periods = [key for key in group.keys() if key != "ETERNITY"]
        period = sorted(periods)[0] if periods else sorted(group.keys())[0]
    values = group[period][:]
    if getattr(values, "dtype", None) is not None and values.dtype.kind in {"O", "S"}:
        return (
            pd.Series(values)
            .map(
                lambda value: (
                    value.decode("utf-8") if isinstance(value, bytes) else value
                )
            )
            .to_numpy()
        )
    return values


def _core_h5_entity_lengths(h5_file: h5py.File, year: int) -> dict[str, int]:
    lengths: dict[str, int] = {}
    for entity, id_column in US_ENTITY_ID_COLUMNS.items():
        if id_column in h5_file:
            lengths[entity] = len(_read_core_h5_period_values(h5_file, id_column, year))
    return lengths


def _core_h5_variable_entities() -> tuple[dict[str, str], dict[str, str]]:
    """Return each variable's entity, and the pending renames ``{legacy: live}``."""
    from policyengine_us.system import system

    entities = {
        name: variable.entity.key for name, variable in system.variables.items()
    }
    # A stored input the engine has since renamed belongs to its live input's
    # entity. Without this its entity is guessed from its length, and a column
    # as long as two entities is dropped before the rename can map it.
    pending = pending_legacy_input_renames(system.variables)
    for legacy, live in pending.items():
        entities[legacy] = entities[live]
    return entities, pending


def _validate_entity_ids(data: dict[str, pd.DataFrame]) -> None:
    """Reject ambiguous row identities before joining inputs or weights."""
    for entity, frame in data.items():
        entity_id = US_ENTITY_ID_COLUMNS[entity]
        if entity_id not in frame:
            raise ValueError(f"Missing {entity_id} for native entity alignment")
        if frame[entity_id].isna().any() or frame[entity_id].duplicated().any():
            raise ValueError(
                f"Native entity alignment requires unique nonmissing {entity_id} values"
            )


def _assign_missing_entity_weights(data: dict[str, pd.DataFrame]) -> None:
    """Project missing weights from calibrated households through native IDs.

    Both supported HDF layouts use this mapping. Existing weight columns are
    retained; group weights are one household weight, never sums of person
    weights. Missing or ambiguous links cannot silently produce unweighted rows.
    """
    _validate_entity_ids(data)
    missing = [
        entity for entity in US_ENTITY_KEYS if f"{entity}_weight" not in data[entity]
    ]
    if not missing:
        return
    household = data["household"]
    if "household_id" not in household or "household_weight" not in household:
        raise ValueError(
            "Missing household_id or household_weight for deriving entity weights"
        )
    if (
        household["household_id"].isna().any()
        or household["household_id"].duplicated().any()
    ):
        raise ValueError(
            "Deriving entity weights requires unique nonmissing household_id values"
        )
    if household["household_weight"].isna().any():
        raise ValueError(
            "Cannot derive entity weights from missing household_weight values"
        )

    household_weights = household.set_index("household_id")["household_weight"]
    person = data["person"]

    def person_link(entity: str) -> str:
        native = US_PERSON_ENTITY_ID_COLUMNS[entity]
        alias = US_ENTITY_ID_COLUMNS[entity]
        if native in person:
            return native
        if alias in person:
            return alias
        raise ValueError(f"Missing person {native} link for deriving {entity} weights")

    for entity in missing:
        frame = data[entity]
        weight = US_ENTITY_WEIGHT_COLUMNS[entity]
        if frame.empty:
            frame[weight] = pd.Series(index=frame.index, dtype=household_weights.dtype)
            continue
        household_link = person_link("household")
        if entity == "person":
            weights = person[household_link].map(household_weights)
        else:
            entity_id = US_ENTITY_ID_COLUMNS[entity]
            if entity_id not in frame:
                raise ValueError(f"Missing {entity_id} for deriving {weight}")
            entity_link = person_link(entity)
            relationships = person[[entity_link, household_link]].drop_duplicates()
            if relationships[entity_link].duplicated().any():
                raise ValueError(
                    f"Cannot derive {weight}: {entity_id} spans multiple households"
                )
            weight_lookup = relationships.set_index(entity_link)[household_link].map(
                household_weights
            )
            weights = frame[entity_id].map(weight_lookup)
        if weights.isna().any():
            raise ValueError(
                f"Cannot derive {weight}: missing or unknown native household/entity links"
            )
        frame[weight] = weights


def _load_policyengine_core_h5(path: Path, year: int) -> USYearData:
    """Load a PolicyEngine core variable/period H5 into .py entity DataFrames."""

    data = {entity: pd.DataFrame() for entity in US_ENTITY_KEYS}
    variable_entities, pending_renames = _core_h5_variable_entities()

    with h5py.File(path, "r") as h5_file:
        entity_lengths = _core_h5_entity_lengths(h5_file, year)
        for variable_name in h5_file.keys():
            live_name = pending_renames.get(variable_name)
            if live_name is not None and live_name not in h5_file:
                # A stored legacy column is mapped onto every month of the
                # year, so a part-year value is refused, as it is when
                # ``managed_microsimulation`` reads this file. A file that
                # also stores the live name loads that natively, and its
                # legacy column is left alone on both paths.
                node = h5_file[variable_name]
                check_yearly_periods(
                    variable_name,
                    node.keys() if isinstance(node, h5py.Group) else [],
                    path,
                )
            values = _read_core_h5_period_values(h5_file, variable_name, year)
            entity = variable_entities.get(variable_name)
            if entity is None:
                matching_entities = [
                    key
                    for key, length in entity_lengths.items()
                    if length == len(values)
                ]
                if len(matching_entities) != 1:
                    continue
                entity = matching_entities[0]
            if entity not in data:
                continue
            data[entity][variable_name] = values

    _assign_missing_entity_weights(data)

    return USYearData(
        person=MicroDataFrame(data["person"], weights="person_weight"),
        household=MicroDataFrame(data["household"], weights="household_weight"),
        tax_unit=MicroDataFrame(data["tax_unit"], weights="tax_unit_weight"),
        spm_unit=MicroDataFrame(data["spm_unit"], weights="spm_unit_weight"),
        family=MicroDataFrame(data["family"], weights="family_weight"),
        marital_unit=MicroDataFrame(
            data["marital_unit"], weights="marital_unit_weight"
        ),
    )


def _require_self_contained_hdf5(
    path: str | Path, label: str = "Native local HDF5"
) -> None:
    """Refuse HDF5 links or storage that refer to bytes outside the file."""

    def check_node(_name, node):
        if isinstance(node, h5py.Group):
            external = any(
                isinstance(node.get(key, getlink=True), h5py.ExternalLink)
                for key in node
            )
        elif isinstance(node, h5py.Dataset):
            external = bool(node.external) or (
                node.is_virtual
                and any(source.file_name != "." for source in node.virtual_sources())
            )
        else:
            return
        if external:
            raise ValueError(f"{label} must be self-contained")

    if h5py.is_hdf5(path):
        with h5py.File(path, "r") as file:
            check_node("/", file)
            file.visititems(check_node)


def _validate_annual_file_year(path: str, year: int) -> None:
    """Reject a mislabeled producer artifact before any engine interpretation.

    Every annual route calls this first. The certified SHA-256 covers only
    the file's own bytes, so a link to bytes elsewhere is refused before its
    year, record or tables are read.
    """
    _require_self_contained_hdf5(path, f"Annual dataset {path}")
    with pd.HDFStore(path, mode="r") as store:
        if "_time_period" not in store:
            raise ValueError(f"Annual dataset {path} requires _time_period={year}")
        stored = store["_time_period"]
        if len(stored) != 1 or stored.iloc[0] != year:
            raise ValueError(
                f"Annual dataset {path} has _time_period={stored.tolist()}, expected {year}"
            )


#: H5 dataset holding, as UTF-8 JSON, the record a projected annual year file
#: carries of the engine it was materialized for and the series it used.
ANNUAL_MATERIALIZATION_H5_DATASET = "policyengine_annual_materialization"

#: Relative tolerance for a recorded series value against the installed
#: engine's. Values are float64 round-tripped through JSON, so equal series
#: match exactly; the tolerance only absorbs representation noise.
_SERIES_REL_TOL = 1e-12


def _validate_annual_materialization(
    path: str, year: int, base_year: int
) -> Optional[dict]:
    """Refuse a projected year file whose series differ from the installed engine's.

    A family's base-year file is the certified base and carries no record;
    a declared base that carries one is a projected file and is refused.
    Every later year file was materialized from that base for a named
    policyengine-us version, with the uprating series it was solved against:
    ``totals`` and ``indices``, each ``{parameter path: {year: value}}``, with
    at least one series between them, canonical year keys and values read as
    ``parameter("<year>-01-01")``. The file is refused when it carries no
    readable record, when the record does not describe this year and base or
    names no series, or when any recorded value differs from the installed
    engine's baseline value for that path and year, so its values are never
    read under series they were not built for.

    Returns:
        The record for a projected year, or ``None`` for the base year.
    """
    with h5py.File(path, "r") as file:
        record = _read_json_dataset(file, ANNUAL_MATERIALIZATION_H5_DATASET)
    if year == base_year:
        if record is not _ABSENT_RECORD:
            raise ValueError(
                f"Annual base {year} file {path} carries a materialization "
                f"record ({ANNUAL_MATERIALIZATION_H5_DATASET}), so it is a "
                "projected file, not a certified base"
            )
        return None
    engine = record.get("engine") if isinstance(record, dict) else None
    if (
        not isinstance(record, dict)
        or not isinstance(engine, dict)
        or engine.get("package") != "policyengine-us"
        or not isinstance(engine.get("version"), str)
        or not engine["version"].strip()
        or record.get("year") != year
        or record.get("base_year") != base_year
        or not isinstance(record.get("totals"), dict)
        or not isinstance(record.get("indices"), dict)
        or not (record["totals"] or record["indices"])
    ):
        raise ValueError(
            f"Annual {year} file {path} has no readable materialization record "
            f"for {year} from base {base_year} "
            f"({ANNUAL_MATERIALIZATION_H5_DATASET}), so its series cannot be "
            "checked against the installed engine"
        )
    built_for = engine["version"]
    installed = importlib_metadata.version("policyengine-us")
    for kind in ("totals", "indices"):
        for name, values in record[kind].items():
            from policyengine_core.parameters.operations.get_parameter import (
                get_parameter,
            )
            from policyengine_us.system import system

            if not isinstance(values, dict) or not {
                str(base_year),
                str(year),
            } <= set(values):
                raise ValueError(
                    f"Annual {year} file {path} records {kind} series {name!r} "
                    f"without its {base_year} and {year} values"
                )
            try:
                parameter = get_parameter(system.parameters, name)
            except ValueError as error:
                raise ValueError(
                    f"Annual {year} file {path} was materialized for "
                    f"policyengine-us {built_for} with series {name!r}, which "
                    f"the installed policyengine-us {installed} does not have"
                ) from error
            for value_year, recorded in values.items():
                # A finite number under a canonical year key. A key such as
                # "02025", a boolean, an infinity or an integer too large for
                # a float is refused here; a string fails the comparison.
                current = None
                try:
                    current = float(parameter(f"{int(value_year)}-01-01"))
                    matches = (
                        value_year == str(int(value_year))
                        and not isinstance(recorded, bool)
                        and math.isfinite(recorded)
                        and math.isclose(
                            current, recorded, rel_tol=_SERIES_REL_TOL, abs_tol=0
                        )
                    )
                except (TypeError, ValueError, OverflowError):
                    # The engine's value, if read, still goes in the message.
                    matches = False
                if not matches:
                    raise ValueError(
                        f"Annual {year} file {path} was materialized for "
                        f"policyengine-us {built_for}: its {kind} series "
                        f"{name!r} is {recorded!r} in {value_year}, but the "
                        f"installed policyengine-us {installed} gives {current!r}. "
                        "Use the engine it was materialized for, or a release "
                        "materialized for this engine."
                    )
    return record


def _validate_annual_hydration(path: Path, year: int, metadata: dict) -> None:
    """Check an annual dataset's file as its loader did, before reading it.

    The file must be the one its recorded pin names (SHA-256), self-contained,
    labelled with its year, and, for a projected year, carry a record whose
    series match the installed engine.
    """
    references = metadata.get("annual_input_sources") or {}
    reference = references.get(str(year))
    if not isinstance(reference, dict):
        raise ValueError(
            f"Annual dataset {path} has no recorded pin for {year}, so its "
            "file cannot be checked"
        )
    if sha256_file(path) != reference.get("sha256"):
        raise ValueError(
            f"Annual {year} file {path} does not match its recorded SHA-256 "
            f"({reference.get('sha256')})"
        )
    _validate_annual_file_year(str(path), year)
    _validate_annual_materialization(
        str(path), year, min(int(input_year) for input_year in references)
    )


def _annual_history_problem(dataset: Any) -> Optional[str]:
    """Why an annual dataset can neither run nor reuse a saved output, if so.

    ``run()`` and both output caches (in memory and on disk) ask this, so no
    cache serves an output that a fresh run would refuse.
    """
    metadata = getattr(dataset, "metadata", None) or {}
    if not metadata.get("annual_dataset_family"):
        return None
    for reference in (metadata.get("annual_input_sources") or {}).values():
        if legacy_spm_source(reference.get("sha256")) is not None:
            return "Annual dataset families do not support legacy SPM declarations."
    return None


def _annual_dataset(
    source: DatasetSource,
    family: str,
    year: int,
    input_sources: Optional[dict] = None,
    *,
    base_year: int,
) -> PolicyEngineUSDataset:
    if input_sources:
        _require_annual_pin(source, input_sources.get(str(year)), year)
    _validate_annual_file_year(source.path, year)
    _validate_annual_materialization(source.path, year, base_year)
    identity = hashlib.sha256(
        json.dumps(
            {
                "source": source.source_uri,
                "sha256": source.bundle_dataset.sha256
                if source.bundle_dataset is not None
                else sha256_file(Path(source.path)),
                "year": year,
                "annual_input_sources": input_sources or {},
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    metadata = {
        "annual_dataset_family": family,
        "annual_input_sources": input_sources or {},
        **build_runtime_dataset_provenance(
            source.source_uri, source.path, source.bundle_dataset
        ),
    }
    # The checks above ran on this file, so the tables are read here, once,
    # rather than by load(), which would repeat them.
    data = _read_us_dataset_file(Path(source.path), year, metadata)
    return PolicyEngineUSDataset(
        id=f"{family}_{year}_{identity}",
        name=f"{family}-year-{year}",
        description=f"Certified annual US inputs for {year} from {family}",
        filepath=source.path,
        year=year,
        metadata=metadata,
        data=data,
    )


def _require_annual_pin(source: DatasetSource, pin: Any, year: int) -> None:
    """Refuse a materialized bundle file other than the one a year's pin names.

    Materialization checks a bundle file's SHA-256 against the key it fetched;
    this checks that key's file is the one the family recorded for the year.
    """
    if source.bundle_dataset is None:
        return
    if (
        not isinstance(pin, dict)
        or source.source_uri != pin.get("uri")
        or source.bundle_dataset.sha256 != pin.get("sha256")
    ):
        raise ValueError(
            f"Annual {year} input {source.source_uri} does not match the pin "
            f"its family records for {year}"
        )


def _annual_input_sources(manifest, dataset: Optional[str], year: int) -> dict:
    """Freeze the history pins without fetching any earlier inputs."""
    return {
        str(input_year): {
            "dataset": artifact,
            "uri": build_hf_uri(
                reference.repo_id or manifest.data_package.repo_id,
                reference.path,
                reference.revision or _artifact_revision(manifest.data_package),
            ),
            "sha256": reference.sha256,
        }
        for input_year, artifact in _dataset_years(
            manifest, dataset, include_history=True
        ).items()
        if input_year <= year
        for reference in [manifest.datasets[artifact]]
    }


def _validate_annual_tables(reference: dict, annual: dict, year: int) -> None:
    for entity, baseline_table in reference.items():
        baseline_table = pd.DataFrame(baseline_table)
        annual_table = pd.DataFrame(annual[entity])
        identifiers = [name for name in baseline_table if name.endswith("_id")]
        if (
            not baseline_table.columns.equals(annual_table.columns)
            or len(baseline_table) != len(annual_table)
            or not baseline_table[identifiers].equals(annual_table[identifiers])
        ):
            raise ValueError(
                f"Annual {year} {entity} schema, rows or IDs differ from the source year"
            )


def _derived_cache_identity() -> dict:
    from .spm import resolve_spm_selection

    return {
        # 2: annual year files are checked against the engine's series.
        "format": 2,
        "model": _runtime_policyengine_us_metadata(),
        "core": importlib_metadata.version("policyengine-core"),
        "wrapper": importlib_metadata.version("policyengine"),
        "spm": resolve_spm_selection(),
    }


def create_datasets(
    datasets: Optional[list[str]] = None,
    years: list[int] = [2024, 2025, 2026, 2027, 2028],
    data_folder: str = "./data",
    allow_unmanaged: bool = False,
) -> dict[str, PolicyEngineUSDataset]:
    """Create PolicyEngineUSDataset instances from logical dataset names or URLs.

    Each year file is written to ``{data_folder}/{dataset_stem}_year_{year}.h5``
    and stamped with its source and runtime identity, the register of
    renamed stored inputs and the year-file format revision (see
    ``legacy_inputs.YEAR_FILE_STAMP_H5_DATASET``), which ``ensure_datasets``
    and ``load_datasets`` check.

    Args:
        datasets: List of logical dataset names or HuggingFace dataset URLs
        years: List of years to extract data for
        data_folder: Directory to save the dataset files

    Returns:
        Datasets keyed by artifact filename stem and year. An annual family's
        are keyed by the family's bundle key and year.
    """
    from policyengine_us import Microsimulation

    from policyengine.tax_benefit_models.us.model import _us_runtime_versions
    from policyengine.tax_benefit_models.us.spm import resolve_spm_selection

    dataset_requests: list[Optional[str]] = datasets or [None]
    result = {}
    manifest = get_release_manifest("us")
    for dataset in dataset_requests:
        annual_years = _dataset_years(manifest, dataset)
        if annual_years:
            # Every selector of a family (its key, an alias, its URI) shares
            # one result key: the key the bundle stores.
            family = _annual_selector_name(manifest, dataset)
            for year in years:
                _dataset_for_year(manifest, dataset, year)
                source = materialize_dataset(
                    "us",
                    dataset,
                    year=year,
                    allow_unmanaged=allow_unmanaged,
                    data_dir=Path(data_folder),
                )
                result[f"{family}_{year}"] = _annual_dataset(
                    source,
                    family,
                    year,
                    input_sources=_annual_input_sources(manifest, dataset, year),
                    base_year=min(
                        _dataset_years(manifest, dataset, include_history=True)
                    ),
                )
            continue
        # A bundle URI supplied by a region registry selects the same source
        # as its logical name.
        selection = dataset
        if dataset is not None and dataset.startswith("hf://"):
            selection = _managed_source_name(dataset) or dataset
        source = materialize_dataset(
            "us",
            selection,
            allow_unmanaged=allow_unmanaged,
            data_dir=Path(data_folder),
        )
        dataset_stem = source.name
        if source.bundle_dataset is None and "://" not in source.source_uri:
            if not Path(source.path).is_file():
                raise ValueError(
                    f"Explicit local US dataset must be a file: {source.path!r}"
                )
            _require_self_contained_hdf5(source.path)
        stamp = year_file_stamp()
        if years:
            stamp["identity"] = {
                "source": _year_file_source(source, selection),
                "runtime_packages": _us_runtime_versions(),
            }
        sim = Microsimulation(dataset=source.path, spm=resolve_spm_selection())
        # Map stored inputs the engine has since renamed before extracting,
        # so each year's file stores the live input rather than dropping it.
        legacy_input_renames = apply_legacy_input_renames_to_microsimulation(sim)
        # BACKWARD COMPATIBILITY (#597, #598): a legacy certified source
        # carries no SPM declarations, so derive them while its stored
        # evidence is still available; year files keep model inputs only.
        legacy_spm = _legacy_spm_declarations(
            sim, source.bundle_dataset, Path(data_folder)
        )

        if years and source.bundle_dataset is None:
            if _year_file_source(source, selection) != stamp["identity"]["source"]:
                raise ValueError("US year-file source changed during construction")

        for year in years:
            # Get all input variables from the simulation
            # We'll calculate each input variable for the specified year
            entity_data = {
                "person": {},
                "household": {},
                "marital_unit": {},
                "family": {},
                "spm_unit": {},
                "tax_unit": {},
            }

            # First, get ID columns which are structural (not input variables)
            # These define entity membership and relationships
            # For person-level links to group entities, use person_X_id naming
            id_variables = {
                "person": [
                    "person_id",
                    "person_household_id",
                    "person_marital_unit_id",
                    "person_family_id",
                    "person_spm_unit_id",
                    "person_tax_unit_id",
                ],
                "household": ["household_id"],
                "marital_unit": ["marital_unit_id"],
                "family": ["family_id"],
                "spm_unit": ["spm_unit_id"],
                "tax_unit": ["tax_unit_id"],
            }

            for entity_key, var_names in id_variables.items():
                for id_var in var_names:
                    if id_var in sim.tax_benefit_system.variables:
                        values = sim.calculate(id_var, period=year).values
                        entity_data[entity_key][id_var] = values

            # Get input variables and calculate them for this year
            for variable_name in sim.input_variables:
                variable = sim.tax_benefit_system.variables[variable_name]
                entity_key = variable.entity.key

                # Calculate the variable for the given year
                values = sim.calculate(variable_name, period=year).values

                # Store in the appropriate entity dictionary
                entity_data[entity_key][variable_name] = values

            # Build entity DataFrames
            person_df = pd.DataFrame(entity_data["person"])
            household_df = pd.DataFrame(entity_data["household"])
            marital_unit_df = pd.DataFrame(entity_data["marital_unit"])
            family_df = pd.DataFrame(entity_data["family"])
            spm_unit_df = pd.DataFrame(entity_data["spm_unit"])
            tax_unit_df = pd.DataFrame(entity_data["tax_unit"])

            # Add weight columns - household weights are primary, map to all entities
            # Person weights = household weights (mapped via person_household_id)
            if "household_weight" in household_df.columns:
                # Only add person_weight if it doesn't already exist
                if "person_weight" not in person_df.columns:
                    person_df = person_df.merge(
                        household_df[["household_id", "household_weight"]],
                        left_on="person_household_id",
                        right_on="household_id",
                        how="left",
                    )
                    person_df = person_df.rename(
                        columns={"household_weight": "person_weight"}
                    )
                    person_df = person_df.drop(
                        columns=["household_id"], errors="ignore"
                    )

                # Map household weights to other group entities via person table
                for entity_name, entity_df, person_id_col, entity_id_col in [
                    (
                        "marital_unit",
                        marital_unit_df,
                        "person_marital_unit_id",
                        "marital_unit_id",
                    ),
                    ("family", family_df, "person_family_id", "family_id"),
                    (
                        "spm_unit",
                        spm_unit_df,
                        "person_spm_unit_id",
                        "spm_unit_id",
                    ),
                    (
                        "tax_unit",
                        tax_unit_df,
                        "person_tax_unit_id",
                        "tax_unit_id",
                    ),
                ]:
                    # Only add entity weight if it doesn't already exist
                    if f"{entity_name}_weight" not in entity_df.columns:
                        # Get household_id for each entity from person table
                        entity_household_map = person_df[
                            [person_id_col, "person_household_id"]
                        ].drop_duplicates()
                        entity_df = entity_df.merge(
                            entity_household_map,
                            left_on=entity_id_col,
                            right_on=person_id_col,
                            how="left",
                        )
                        entity_df = entity_df.merge(
                            household_df[["household_id", "household_weight"]],
                            left_on="person_household_id",
                            right_on="household_id",
                            how="left",
                        )
                        entity_df = entity_df.rename(
                            columns={"household_weight": f"{entity_name}_weight"}
                        )
                        entity_df = entity_df.drop(
                            columns=[
                                "household_id",
                                "person_household_id",
                                person_id_col,
                            ],
                            errors="ignore",
                        )

                    # Update the entity_data
                    if entity_name == "marital_unit":
                        marital_unit_df = entity_df
                    elif entity_name == "family":
                        family_df = entity_df
                    elif entity_name == "spm_unit":
                        spm_unit_df = entity_df
                    elif entity_name == "tax_unit":
                        tax_unit_df = entity_df

            metadata: dict[str, Any] = {
                RENAMES_RECORD_KEY: dict(sorted(legacy_input_renames.items()))
            }
            if legacy_spm is not None:
                # BACKWARD COMPATIBILITY (#597, #598): store the derived
                # declarations as the ordinary inputs newer sources carry.
                add_to_year_file_frames(person_df, spm_unit_df, legacy_spm)
                metadata[LEGACY_SPM_RECORD_KEY] = legacy_spm.record.model_dump(
                    mode="json"
                )

            us_dataset = PolicyEngineUSDataset(
                id=f"{dataset_stem}_year_{year}",
                name=f"{dataset_stem}-year-{year}",
                description=f"US Dataset for year {year} based on {dataset_stem}",
                filepath=f"{data_folder}/{dataset_stem}_year_{year}.h5",
                year=int(year),
                metadata=metadata,
                data=USYearData(
                    person=MicroDataFrame(person_df, weights="person_weight"),
                    household=MicroDataFrame(household_df, weights="household_weight"),
                    marital_unit=MicroDataFrame(
                        marital_unit_df, weights="marital_unit_weight"
                    ),
                    family=MicroDataFrame(family_df, weights="family_weight"),
                    spm_unit=MicroDataFrame(spm_unit_df, weights="spm_unit_weight"),
                    tax_unit=MicroDataFrame(tax_unit_df, weights="tax_unit_weight"),
                ),
            )
            destination = Path(us_dataset.filepath)
            destination.parent.mkdir(parents=True, exist_ok=True)
            # Publish the tables and their stamp together.
            with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
                temporary = Path(directory) / destination.name
                us_dataset.model_copy(update={"filepath": str(temporary)}).save()
                write_year_file_stamp(temporary, stamp)
                temporary.replace(destination)

            dataset_key = f"{dataset_stem}_{year}"
            result[dataset_key] = us_dataset

    return result


def _legacy_spm_declarations(
    sim: Any,
    bundle_dataset: Optional[MaterializedDataset],
    data_folder: Path,
) -> Optional[LegacySPMDeclarations]:
    """Derive the SPM declarations a legacy certified source lacks.

    BACKWARD COMPATIBILITY (#597, #598). Only a bundle dataset whose verified
    SHA-256 is registered in ``legacy_spm.registry`` gets any; see
    ``legacy_spm``.
    """
    source = legacy_spm_source(bundle_dataset.sha256 if bundle_dataset else None)
    if source is None:
        return None
    declarations, _ = derive_from_stored_tables(
        source, getattr(sim, "dataset", None), data_dir=data_folder
    )
    return declarations


def _managed_source_name(dataset: Optional[str]) -> Optional[str]:
    manifest = get_release_manifest("us")
    if dataset is None or dataset == manifest.default_dataset_uri:
        return manifest.default_dataset
    if (key := manifest.bundled_dataset_key(dataset)) in manifest.datasets:
        return key
    if not dataset.startswith("hf://"):
        return None
    return next(
        (
            name
            for name in manifest.datasets
            if resolve_dataset_reference("us", name) == dataset
        ),
        None,
    )


def _managed_source_sha256(dataset: Optional[str]) -> Optional[str]:
    """Return the digest declared for a bundled name or URI."""
    name = _managed_source_name(dataset)
    if name is None:
        return None
    return get_release_manifest("us").datasets[name].sha256


def _year_file_source(source: DatasetSource, selection: Optional[str]) -> dict:
    if source.bundle_dataset is not None:
        name = _managed_source_name(selection)
        return {
            "kind": "bundle",
            "uri": resolve_dataset_reference("us", name) if name else source.source_uri,
            "sha256": source.bundle_dataset.sha256,
        }
    path = Path(source.path)
    if "://" in source.source_uri:
        return {
            "kind": "remote",
            "uri": source.source_uri,
            "sha256": sha256_file(path),
        }
    return {"kind": "local", "sha256": sha256_file(path)}


def _year_file_request(
    dataset: str, data_folder: str, *, allow_local: bool
) -> tuple[str, dict]:
    from policyengine.tax_benefit_models.us.model import _us_runtime_versions

    managed_name = _managed_source_name(dataset)
    path = _us_local_dataset_path(dataset) if managed_name is None else None
    if path is None:
        _require_us_data_certification()
        uri = resolve_dataset_reference("us", dataset)
        sha256 = _managed_source_sha256(dataset)
        if sha256 is not None:
            source = {"kind": "bundle", "uri": uri, "sha256": sha256}
        else:
            path = Path(data_folder) / Path(uri.rsplit("@", 1)[0]).name
            source = {
                "kind": "remote",
                "uri": uri,
                "sha256": sha256_file(path) if path.is_file() else None,
            }
    else:
        if not allow_local:
            raise ValueError(
                "Pass allow_unmanaged=True to use an explicit local dataset"
            )
        if not path.is_file():
            raise ValueError(f"Explicit local US dataset must be a file: {dataset!r}")
        uri = str(path)
        source = {"kind": "local", "sha256": sha256_file(path)}
    return dataset_logical_name(uri), {
        "source": source,
        "runtime_packages": _us_runtime_versions(),
    }


def _expected_legacy_spm_profile(dataset: Optional[str]) -> Optional[LegacySPMProfile]:
    """Return the legacy SPM profile a dataset reference's year files need."""
    source = legacy_spm_source(_managed_source_sha256(dataset))
    return expected_profile(source) if source is not None else None


def load_datasets(
    datasets: Optional[list[str]] = None,
    years: list[int] = [2024, 2025, 2026, 2027, 2028],
    data_folder: str = "./data",
) -> dict[str, PolicyEngineUSDataset]:
    """Load PolicyEngineUSDataset instances from saved HDF5 files.

    A year file is refused unless its source and runtime match and
    ``create_datasets`` stamped it with the current register of renamed stored
    inputs and year-file format revision
    (see ``legacy_inputs.year_file_stamp_problem``). A file cut before a
    register entry was added may have lost that input, as files that
    policyengine.py 6.1.1 and earlier cut from the certified default lost the
    WIC take-up draw. The error says why, and names the renames the file may
    lack when its register is the reason.

    An annual family has no year files. Its pinned source files are
    materialized as ``create_datasets`` does, and any not yet cached are
    fetched.

    Args:
        datasets: US bundle selectors, including supported aliases, Hugging
            Face references, or local source paths
        years: List of years to load data for
        data_folder: Directory containing the dataset files

    Returns:
        Datasets keyed by artifact filename stem and year. An annual family's
        are keyed by the family's bundle key and year.
    """
    datasets = datasets or [get_release_manifest("us").default_dataset]
    result = {}
    manifest = get_release_manifest("us")
    for dataset in datasets:
        if _dataset_years(manifest, dataset):
            result.update(
                create_datasets(
                    datasets=[dataset], years=years, data_folder=data_folder
                )
            )
            continue
        dataset_stem, identity = _year_file_request(
            dataset, data_folder, allow_local=True
        )
        for year in years:
            filepath = Path(data_folder) / f"{dataset_stem}_year_{year}.h5"
            before = filepath.stat()
            problem = year_file_stamp_problem(filepath, identity=identity)
            if problem is not None:
                raise ValueError(
                    f"US year file {filepath} is out of date: {problem}. "
                    "Regenerate it with ensure_datasets() or "
                    "create_datasets()."
                )
            # BACKWARD COMPATIBILITY (#597, #598): a legacy source's year
            # file must carry exactly the declarations this release derives.
            legacy_problem = year_file_problem(
                filepath, _expected_legacy_spm_profile(dataset)
            )
            if legacy_problem is not None:
                raise ValueError(
                    f"US year file {filepath} is out of date: "
                    f"{legacy_problem}. Regenerate it with ensure_datasets() "
                    "or create_datasets()."
                )
            us_dataset = PolicyEngineUSDataset(
                name=f"{dataset_stem}-year-{year}",
                description=f"US Dataset for year {year} based on {dataset_stem}",
                filepath=str(filepath),
                year=year,
            )
            after = filepath.stat()
            if (
                not os.path.samestat(before, after)
                or before.st_mtime_ns != after.st_mtime_ns
            ):
                raise ValueError(f"US year file {filepath} changed during loading")

            dataset_key = f"{dataset_stem}_{year}"
            result[dataset_key] = us_dataset

    return result


CALIBRATION_QUALITY_RANK = {
    "aggregate": 0,
    "approximate": 1,
    "exact": 2,
}


def _metadata_path_for_h5(path: Path) -> Path:
    return Path(f"{path}.metadata.json")


def _load_dataset_metadata(
    path: Path,
    require_metadata: bool,
) -> tuple[dict, Optional[Path]]:
    metadata_path = _metadata_path_for_h5(path)
    if not metadata_path.exists():
        if require_metadata:
            raise FileNotFoundError(
                f"Long-term dataset metadata missing for {path}. Expected "
                f"{metadata_path}."
            )
        return {}, None
    return json.loads(metadata_path.read_text(encoding="utf-8")), metadata_path


def _quality_rank(quality: str) -> int:
    try:
        return CALIBRATION_QUALITY_RANK[quality]
    except KeyError as error:
        valid = ", ".join(sorted(CALIBRATION_QUALITY_RANK))
        raise ValueError(
            f"Unknown calibration quality {quality!r}. Valid qualities: {valid}."
        ) from error


def _require_metadata_value(
    metadata: dict,
    path: Path,
    label: str,
    actual: Any,
    expected: Any,
) -> None:
    if expected is None:
        return
    if actual != expected:
        raise ValueError(
            f"Long-term dataset {path} has {label}={actual!r}, expected {expected!r}."
        )


def _policyengine_us_git_sha(policyengine_us_metadata: dict) -> Optional[str]:
    direct_url = policyengine_us_metadata.get("direct_url") or {}
    vcs_info = direct_url.get("vcs_info") or {}
    for key in ("commit_id", "git_commit_id", "vcs_commit_id"):
        value = vcs_info.get(key) or policyengine_us_metadata.get(key)
        if value:
            return str(value)
    return None


def _runtime_policyengine_us_metadata() -> dict[str, Any]:
    try:
        distribution = importlib_metadata.distribution("policyengine-us")
    except importlib_metadata.PackageNotFoundError:
        return {}

    result: dict[str, Any] = {"version": distribution.version}
    direct_url_text = distribution.read_text("direct_url.json")
    if direct_url_text:
        try:
            result["direct_url"] = json.loads(direct_url_text)
        except json.JSONDecodeError:
            result["direct_url"] = {}
    package_file = _runtime_policyengine_us_package_file()
    if package_file is not None:
        result["package_file_sha256"] = sha256_file(package_file)
        result["package_tree_sha256"] = _sha256_directory(package_file.parent)
    return result


def _runtime_policyengine_us_version() -> Optional[str]:
    try:
        return importlib_metadata.version("policyengine-us")
    except importlib_metadata.PackageNotFoundError:
        return None


def _runtime_policyengine_us_package_file() -> Optional[Path]:
    spec = importlib.util.find_spec("policyengine_us")
    if spec is None or spec.origin is None:
        return None
    path = Path(spec.origin)
    return path if path.exists() else None


def _sha256_directory(path: Path) -> str:
    digest = hashlib.sha256()
    for file_path in sorted(path.rglob("*")):
        if not file_path.is_file():
            continue
        if "__pycache__" in file_path.parts or file_path.suffix in {".pyc", ".pyo"}:
            continue
        relative_path = file_path.relative_to(path).as_posix()
        contents = file_path.read_bytes()
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(contents)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(contents)
        digest.update(b"\0")
    return digest.hexdigest()


def _validate_runtime_policyengine_us_match(
    metadata: dict,
    *,
    path: Path,
) -> None:
    policyengine_us = metadata.get("policyengine_us") or {}
    runtime_policyengine_us = _runtime_policyengine_us_metadata()
    metadata_version = policyengine_us.get("version")
    runtime_version = runtime_policyengine_us.get("version")

    if metadata_version and runtime_version != metadata_version:
        raise ValueError(
            f"Long-term dataset {path} was built with policyengine-us "
            f"version {metadata_version!r}, but the installed runtime is "
            f"{runtime_version!r}."
        )

    metadata_git_sha = _policyengine_us_git_sha(policyengine_us)
    runtime_git_sha = _policyengine_us_git_sha(runtime_policyengine_us)
    if metadata_git_sha and runtime_git_sha != metadata_git_sha:
        raise ValueError(
            f"Long-term dataset {path} was built with policyengine-us git SHA "
            f"{metadata_git_sha!r}, but the installed runtime has "
            f"{runtime_git_sha!r}."
        )
    for label in ("package_tree_sha256", "package_file_sha256"):
        metadata_hash = policyengine_us.get(label)
        runtime_hash = runtime_policyengine_us.get(label)
        if metadata_hash and runtime_hash != metadata_hash:
            raise ValueError(
                f"Long-term dataset {path} was built with policyengine-us "
                f"{label} {metadata_hash!r}, but the installed runtime has "
                f"{runtime_hash!r}."
            )


def _validate_runtime_policyengine_us_version(expected_version: Optional[str]) -> None:
    if expected_version is None:
        return
    runtime_version = _runtime_policyengine_us_version()
    if runtime_version != expected_version:
        raise ValueError(
            "Managed long-term datasets require policyengine-us runtime "
            f"version {expected_version!r}, but the installed runtime is "
            f"{runtime_version!r}."
        )


def _managed_long_term_dataset_model_version(manifest: Any) -> Optional[str]:
    certification = getattr(manifest, "certification", None)
    built_with_model_version = getattr(
        certification,
        "built_with_model_version",
        None,
    )
    if built_with_model_version:
        return built_with_model_version
    return manifest.model_package.version


def validate_long_term_dataset_metadata(
    metadata: dict,
    *,
    path: Path,
    year: int,
    required_profile: Optional[str] = None,
    required_target_source: Optional[str] = None,
    required_tax_assumption: Optional[str] = None,
    required_support_augmentation_profile: Optional[str] = None,
    required_support_augmentation_target_year: Optional[int] = None,
    required_support_augmentation_target_year_strategy: Optional[str] = None,
    required_support_augmentation_blueprint_base_weight_scale: Optional[float] = None,
    require_support_augmentation_sanitize_clone_non_target_income: Optional[
        bool
    ] = None,
    require_support_augmentation_sanitize_worker_non_target_income: Optional[
        bool
    ] = None,
    minimum_calibration_quality: Optional[str] = None,
    require_validation_passed: bool = False,
    required_policyengine_us_version: Optional[str] = None,
    required_policyengine_us_git_sha: Optional[str] = None,
    require_policyengine_us_clean_build: bool = False,
    require_runtime_policyengine_us_match: bool = False,
) -> None:
    """Validate sidecar metadata for a long-term projected US dataset."""

    metadata_year = metadata.get("year")
    if metadata_year is not None and int(metadata_year) != int(year):
        raise ValueError(
            f"Long-term dataset {path} metadata year={metadata_year!r}, "
            f"expected {year}."
        )

    profile = metadata.get("profile") or {}
    target_source = metadata.get("target_source") or {}
    tax_assumption = metadata.get("tax_assumption") or {}
    support_augmentation = metadata.get("support_augmentation") or {}
    calibration_audit = metadata.get("calibration_audit") or {}
    policyengine_us = metadata.get("policyengine_us") or {}

    _require_metadata_value(
        metadata,
        path,
        "profile.name",
        profile.get("name"),
        required_profile,
    )
    _require_metadata_value(
        metadata,
        path,
        "target_source.name",
        target_source.get("name"),
        required_target_source,
    )
    _require_metadata_value(
        metadata,
        path,
        "tax_assumption.name",
        tax_assumption.get("name"),
        required_tax_assumption,
    )
    _require_metadata_value(
        metadata,
        path,
        "support_augmentation.name",
        support_augmentation.get("name"),
        required_support_augmentation_profile,
    )
    _require_metadata_value(
        metadata,
        path,
        "support_augmentation.target_year",
        support_augmentation.get("target_year"),
        required_support_augmentation_target_year,
    )
    _require_metadata_value(
        metadata,
        path,
        "support_augmentation.target_year_strategy",
        support_augmentation.get("target_year_strategy"),
        required_support_augmentation_target_year_strategy,
    )
    _require_metadata_value(
        metadata,
        path,
        "support_augmentation.blueprint_base_weight_scale",
        support_augmentation.get("blueprint_base_weight_scale"),
        required_support_augmentation_blueprint_base_weight_scale,
    )
    _require_metadata_value(
        metadata,
        path,
        "support_augmentation.sanitize_clone_non_target_income",
        support_augmentation.get("sanitize_clone_non_target_income"),
        require_support_augmentation_sanitize_clone_non_target_income,
    )
    _require_metadata_value(
        metadata,
        path,
        "support_augmentation.sanitize_worker_non_target_income",
        support_augmentation.get("sanitize_worker_non_target_income"),
        require_support_augmentation_sanitize_worker_non_target_income,
    )

    if minimum_calibration_quality is not None:
        quality = calibration_audit.get("calibration_quality")
        if quality is None:
            raise ValueError(
                f"Long-term dataset {path} is missing "
                "calibration_audit.calibration_quality."
            )
        if _quality_rank(quality) < _quality_rank(minimum_calibration_quality):
            raise ValueError(
                f"Long-term dataset {path} has calibration quality {quality!r}, "
                f"below required minimum {minimum_calibration_quality!r}."
            )

    if (
        require_validation_passed
        and calibration_audit.get("validation_passed") is not True
    ):
        raise ValueError(
            f"Long-term dataset {path} has "
            f"calibration_audit.validation_passed="
            f"{calibration_audit.get('validation_passed')!r}; expected true."
        )

    _require_metadata_value(
        metadata,
        path,
        "policyengine_us.version",
        policyengine_us.get("version"),
        required_policyengine_us_version,
    )
    _require_metadata_value(
        metadata,
        path,
        "policyengine_us.git_sha",
        _policyengine_us_git_sha(policyengine_us),
        required_policyengine_us_git_sha,
    )
    if (
        require_policyengine_us_clean_build
        and policyengine_us.get("git_dirty") is not False
    ):
        raise ValueError(
            f"Long-term dataset {path} has policyengine_us.git_dirty="
            f"{policyengine_us.get('git_dirty')!r}; expected false."
        )
    if require_runtime_policyengine_us_match:
        _validate_runtime_policyengine_us_match(metadata, path=path)


def _long_term_dataset_key(dataset_name: str, year: int) -> str:
    return f"{dataset_name}_{int(year)}"


def _build_long_term_dataset(
    *,
    path: Path,
    year: int,
    dataset_name: str,
    metadata: dict,
    metadata_path: Optional[Path],
    dataset_uri: Optional[str] = None,
    materialized: Optional[MaterializedDataset] = None,
) -> PolicyEngineUSDataset:
    dataset = PolicyEngineUSDataset(
        id=_long_term_dataset_key(dataset_name, year),
        name=f"{dataset_name}-{year}",
        description=f"US long-term projected dataset for {year}",
        filepath=str(path),
        year=int(year),
        metadata=metadata,
        metadata_filepath=str(metadata_path) if metadata_path else None,
    )
    if dataset_uri is not None:
        dataset.metadata.setdefault("policyengine_bundle", {})
        dataset.metadata["policyengine_bundle"].update(
            build_runtime_dataset_provenance(
                dataset_uri,
                str(path),
                materialized,
                logical_name=_long_term_dataset_key(dataset_name, year),
            )
        )
    return dataset


def _validate_loaded_long_term_metadata(
    *,
    metadata: dict,
    metadata_path: Optional[Path],
    path: Path,
    year: int,
    required_profile: Optional[str],
    required_target_source: Optional[str],
    required_tax_assumption: Optional[str],
    required_support_augmentation_profile: Optional[str],
    required_support_augmentation_target_year: Optional[int],
    required_support_augmentation_target_year_strategy: Optional[str],
    required_support_augmentation_blueprint_base_weight_scale: Optional[float],
    require_support_augmentation_sanitize_clone_non_target_income: Optional[bool],
    require_support_augmentation_sanitize_worker_non_target_income: Optional[bool],
    minimum_calibration_quality: Optional[str],
    require_validation_passed: bool,
    required_policyengine_us_version: Optional[str],
    required_policyengine_us_git_sha: Optional[str],
    require_policyengine_us_clean_build: bool,
    require_runtime_policyengine_us_match: bool,
) -> None:
    if metadata_path is None:
        return
    validate_long_term_dataset_metadata(
        metadata,
        path=path,
        year=year,
        required_profile=required_profile,
        required_target_source=required_target_source,
        required_tax_assumption=required_tax_assumption,
        required_support_augmentation_profile=required_support_augmentation_profile,
        required_support_augmentation_target_year=(
            required_support_augmentation_target_year
        ),
        required_support_augmentation_target_year_strategy=(
            required_support_augmentation_target_year_strategy
        ),
        required_support_augmentation_blueprint_base_weight_scale=(
            required_support_augmentation_blueprint_base_weight_scale
        ),
        require_support_augmentation_sanitize_clone_non_target_income=(
            require_support_augmentation_sanitize_clone_non_target_income
        ),
        require_support_augmentation_sanitize_worker_non_target_income=(
            require_support_augmentation_sanitize_worker_non_target_income
        ),
        minimum_calibration_quality=minimum_calibration_quality,
        require_validation_passed=require_validation_passed,
        required_policyengine_us_version=required_policyengine_us_version,
        required_policyengine_us_git_sha=required_policyengine_us_git_sha,
        require_policyengine_us_clean_build=require_policyengine_us_clean_build,
        require_runtime_policyengine_us_match=require_runtime_policyengine_us_match,
    )


def load_long_term_datasets(
    years: list[int],
    data_folder: str = "./projected_datasets",
    dataset_template: str = "{year}.h5",
    dataset_name: str = "long_term_cps",
    require_metadata: bool = True,
    required_profile: Optional[str] = None,
    required_target_source: Optional[str] = None,
    required_tax_assumption: Optional[str] = None,
    required_support_augmentation_profile: Optional[str] = None,
    required_support_augmentation_target_year: Optional[int] = None,
    required_support_augmentation_target_year_strategy: Optional[str] = None,
    required_support_augmentation_blueprint_base_weight_scale: Optional[float] = None,
    require_support_augmentation_sanitize_clone_non_target_income: Optional[
        bool
    ] = None,
    require_support_augmentation_sanitize_worker_non_target_income: Optional[
        bool
    ] = None,
    minimum_calibration_quality: Optional[str] = None,
    require_validation_passed: bool = False,
    required_policyengine_us_version: Optional[str] = None,
    required_policyengine_us_git_sha: Optional[str] = None,
    require_policyengine_us_clean_build: bool = False,
    require_runtime_policyengine_us_match: bool = False,
) -> dict[str, PolicyEngineUSDataset]:
    """Load pre-built long-term US projected datasets.

    The country data repo still owns the expensive projection and calibration
    build. This helper lets policyengine.py consume those year-specific H5
    artifacts with sidecar metadata validation, including optional checks that
    the installed ``policyengine-us`` runtime matches the H5 build metadata.
    """
    result = {}
    root = Path(data_folder).expanduser()
    for year in years:
        path = root / dataset_template.format(year=year)
        if not path.exists():
            raise FileNotFoundError(f"Long-term dataset not found: {path}")

        metadata, metadata_path = _load_dataset_metadata(path, require_metadata)
        _validate_loaded_long_term_metadata(
            metadata=metadata,
            metadata_path=metadata_path,
            path=path,
            year=year,
            required_profile=required_profile,
            required_target_source=required_target_source,
            required_tax_assumption=required_tax_assumption,
            required_support_augmentation_profile=(
                required_support_augmentation_profile
            ),
            required_support_augmentation_target_year=(
                required_support_augmentation_target_year
            ),
            required_support_augmentation_target_year_strategy=(
                required_support_augmentation_target_year_strategy
            ),
            required_support_augmentation_blueprint_base_weight_scale=(
                required_support_augmentation_blueprint_base_weight_scale
            ),
            require_support_augmentation_sanitize_clone_non_target_income=(
                require_support_augmentation_sanitize_clone_non_target_income
            ),
            require_support_augmentation_sanitize_worker_non_target_income=(
                require_support_augmentation_sanitize_worker_non_target_income
            ),
            minimum_calibration_quality=minimum_calibration_quality,
            require_validation_passed=require_validation_passed,
            required_policyengine_us_version=required_policyengine_us_version,
            required_policyengine_us_git_sha=required_policyengine_us_git_sha,
            require_policyengine_us_clean_build=require_policyengine_us_clean_build,
            require_runtime_policyengine_us_match=require_runtime_policyengine_us_match,
        )

        _require_self_contained_hdf5(path)
        dataset = _build_long_term_dataset(
            path=path,
            year=year,
            dataset_name=dataset_name,
            metadata=metadata,
            metadata_path=metadata_path,
        )
        result[_long_term_dataset_key(dataset_name, year)] = dataset

    return result


def load_managed_long_term_datasets(
    years: list[int],
    dataset_name: str = "long_term_cps",
    data_folder: str = "./data",
    require_metadata: bool = True,
    required_profile: Optional[str] = None,
    required_target_source: Optional[str] = None,
    required_tax_assumption: Optional[str] = None,
    required_support_augmentation_profile: Optional[str] = None,
    required_support_augmentation_target_year: Optional[int] = None,
    required_support_augmentation_target_year_strategy: Optional[str] = None,
    required_support_augmentation_blueprint_base_weight_scale: Optional[float] = None,
    require_support_augmentation_sanitize_clone_non_target_income: Optional[
        bool
    ] = None,
    require_support_augmentation_sanitize_worker_non_target_income: Optional[
        bool
    ] = None,
    minimum_calibration_quality: Optional[str] = None,
    require_validation_passed: bool = False,
    required_policyengine_us_version: Optional[str] = None,
    required_policyengine_us_git_sha: Optional[str] = None,
    require_policyengine_us_clean_build: bool = False,
    require_runtime_policyengine_us_match: bool = True,
) -> dict[str, PolicyEngineUSDataset]:
    """Load bundled long-term US datasets from the managed release manifest.

    Each requested year must have a logical dataset entry named
    ``{dataset_name}_{year}`` in the bundled US manifest. A verified file in
    ``data_folder`` is reused when available; otherwise the exact
    bundle-certified Hugging Face artifact and its certified metadata sidecar
    are downloaded there.
    """
    _require_us_data_certification()

    manifest = get_release_manifest("us")
    if required_policyengine_us_version is None:
        required_policyengine_us_version = _managed_long_term_dataset_model_version(
            manifest
        )
    runtime_policyengine_us_version = manifest.model_package.version
    require_metadata_runtime_match = (
        require_runtime_policyengine_us_match
        and required_policyengine_us_version == runtime_policyengine_us_version
    )

    result = {}
    for year in years:
        key = _long_term_dataset_key(dataset_name, year)
        path_reference = manifest.datasets.get(key)
        if path_reference is None:
            raise ValueError(
                f"Managed long-term dataset {key!r} is not present in the "
                "bundled US release manifest."
            )
        if not path_reference.sha256:
            raise ValueError(
                f"Managed long-term dataset {key!r} is missing a sha256 in "
                "the bundled US release manifest."
            )
        # An annual family member loads only through its family, which
        # checks its year and materialization record.
        if any(
            key in family.values()
            for family in (getattr(manifest, "dataset_years", None) or {}).values()
        ):
            raise ValueError(
                f"{key!r} is an annual dataset family member, not a long-term "
                f"dataset; load it with ensure_datasets(datasets=[{key!r}], "
                f"years=[{year}])"
            )
        source = materialize_dataset(
            "us",
            key,
            data_dir=Path(data_folder),
        )
        dataset_uri = source.source_uri
        path = Path(source.path)
        metadata, metadata_path = _load_dataset_metadata(path, require_metadata)
        _validate_loaded_long_term_metadata(
            metadata=metadata,
            metadata_path=metadata_path,
            path=path,
            year=year,
            required_profile=required_profile,
            required_target_source=required_target_source,
            required_tax_assumption=required_tax_assumption,
            required_support_augmentation_profile=(
                required_support_augmentation_profile
            ),
            required_support_augmentation_target_year=(
                required_support_augmentation_target_year
            ),
            required_support_augmentation_target_year_strategy=(
                required_support_augmentation_target_year_strategy
            ),
            required_support_augmentation_blueprint_base_weight_scale=(
                required_support_augmentation_blueprint_base_weight_scale
            ),
            require_support_augmentation_sanitize_clone_non_target_income=(
                require_support_augmentation_sanitize_clone_non_target_income
            ),
            require_support_augmentation_sanitize_worker_non_target_income=(
                require_support_augmentation_sanitize_worker_non_target_income
            ),
            minimum_calibration_quality=minimum_calibration_quality,
            require_validation_passed=require_validation_passed,
            required_policyengine_us_version=required_policyengine_us_version,
            required_policyengine_us_git_sha=required_policyengine_us_git_sha,
            require_policyengine_us_clean_build=require_policyengine_us_clean_build,
            require_runtime_policyengine_us_match=require_metadata_runtime_match,
        )
        if require_runtime_policyengine_us_match:
            _validate_runtime_policyengine_us_version(runtime_policyengine_us_version)
        result[key] = _build_long_term_dataset(
            path=path,
            year=year,
            dataset_name=dataset_name,
            metadata=metadata,
            metadata_path=metadata_path,
            dataset_uri=dataset_uri,
            materialized=source.bundle_dataset,
        )

    return result


def ensure_datasets(
    datasets: Optional[list[str]] = None,
    years: list[int] = [2024, 2025, 2026, 2027, 2028],
    data_folder: str = "./data",
    allow_unmanaged: bool = False,
) -> dict[str, PolicyEngineUSDataset]:
    """Ensure datasets exist, loading if available or creating if not.

    Existing year files are reused only when ``create_datasets`` stamped them
    with this release's register of renamed stored inputs and year-file format
    revision (see ``legacy_inputs.year_file_stamp_problem``), and its source and
    runtime identity still match. Bundled sources use the manifest hash.
    Other sources use the hash of the available input file. If any year file
    is missing or out of date, every
    year file is created again from the source dataset, and each out-of-date
    file is logged with the reason.

    Args:
        datasets: US bundle selectors, including supported aliases, or Hugging
            Face references. Local source paths require
            ``allow_unmanaged=True``.
        years: List of years to load/create data for
        data_folder: Directory containing or to save the dataset files

    Returns:
        Datasets keyed by artifact filename stem and year. An annual family's
        are keyed by the family's bundle key and year.
    """
    datasets = datasets or [get_release_manifest("us").default_dataset]

    manifest = get_release_manifest("us")
    if any(_dataset_years(manifest, dataset) for dataset in datasets):
        result = {}
        for dataset in datasets:
            if _dataset_years(manifest, dataset):
                result.update(
                    create_datasets(
                        datasets=[dataset],
                        years=years,
                        data_folder=data_folder,
                        allow_unmanaged=allow_unmanaged,
                    )
                )
            else:
                result.update(
                    ensure_datasets(
                        datasets=[dataset],
                        years=years,
                        data_folder=data_folder,
                        allow_unmanaged=allow_unmanaged,
                    )
                )
        return result

    # Check that every year file exists and is current. A year file cut
    # under another register of renamed stored inputs may have lost one, so
    # it is created again rather than reused.
    all_current = True
    for dataset in datasets:
        dataset_stem, identity = _year_file_request(
            dataset, data_folder, allow_local=allow_unmanaged
        )
        for year in years:
            filepath = Path(f"{data_folder}/{dataset_stem}_year_{year}.h5")
            if not filepath.exists():
                all_current = False
                continue
            problem = year_file_stamp_problem(filepath, identity=identity)
            if problem is not None:
                all_current = False
                logger.warning(
                    "US year file %s is out of date: %s. Creating the year "
                    "files again.",
                    filepath,
                    problem,
                )
                continue
            # BACKWARD COMPATIBILITY (#597, #598): see ``legacy_spm.record``.
            legacy_problem = year_file_problem(
                filepath, _expected_legacy_spm_profile(dataset)
            )
            if legacy_problem is not None:
                all_current = False
                logger.warning(
                    "US year file %s is out of date: %s. Creating the year "
                    "files again.",
                    filepath,
                    legacy_problem,
                )

    if all_current:
        return load_datasets(datasets=datasets, years=years, data_folder=data_folder)
    else:
        return create_datasets(
            datasets=datasets,
            years=years,
            data_folder=data_folder,
            allow_unmanaged=allow_unmanaged,
        )
