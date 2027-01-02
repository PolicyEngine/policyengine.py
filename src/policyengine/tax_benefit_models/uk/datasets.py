import json
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from microdf import MicroDataFrame
from pydantic import ConfigDict, Field

from policyengine.core import Dataset, YearData
from policyengine.provenance.dataset_materialization import (
    materialize_dataset,
)
from policyengine.provenance.manifest import (
    dataset_logical_name,
    get_release_manifest,
    resolve_dataset_reference,
)

#: HDF5 key holding the data year of a UK year file: the year of the observed
#: data the file's tables were projected from (see
#: ``PolicyEngineUKDataset.data_year``). ``create_datasets`` writes it into
#: every year file. Year files written before policyengine.py kept the data
#: year have none: policyengine-uk would take their projected tables as
#: observed data, so ``ensure_datasets`` regenerates them and
#: ``load_datasets`` refuses them.
DATA_YEAR_KEY = "data_year"

#: Prefix of the HDF5 keys holding the data year's entity tables in a year
#: file whose year comes after its data year.
DATA_YEAR_TABLE_PREFIX = "data_year_"

#: Keys of ``PolicyEngineUKDataset.metadata`` holding policyengine-uk's ISA
#: income contract for ``data`` and for ``data_year_data``: whether their
#: savings interest includes ISA interest (``policyengine_uk.data.isa_income``).
#: policyengine-uk takes ISA interest out of the savings interest of the
#: tables it loads and records that in each year's contract, so the tables
#: ``create_datasets`` cuts from its projection need that contract. Without
#: it, policyengine-uk would read them as gross of ISA interest and take the
#: ISA interest out a second time.
ISA_INCOME_CONTRACT_KEY = "isa_income_contract"
DATA_YEAR_ISA_INCOME_CONTRACT_KEY = "data_year_isa_income_contract"

#: HDF5 keys under which a year file stores those contracts, as JSON.
ISA_INCOME_CONTRACT_FILE_KEY = "policyengine_uk_isa_income_contract"
DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY = "policyengine_uk_data_year_isa_income_contract"

_ISA_INCOME_CONTRACT_FILE_KEYS = {
    ISA_INCOME_CONTRACT_KEY: ISA_INCOME_CONTRACT_FILE_KEY,
    DATA_YEAR_ISA_INCOME_CONTRACT_KEY: DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY,
}


def _require_columns(frame: pd.DataFrame, columns: list[str], context: str) -> None:
    """Raise a clear error when join columns needed for weight derivation are absent."""
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise KeyError(
            f"Cannot derive weights for {context}: the {context} frame is "
            f"missing required column(s) {missing}. UK microdata carries only "
            "`household_weight`, so person and benunit weights are derived by "
            "joining on household identifiers."
        )


def derive_person_weight(
    person_df: pd.DataFrame, household_df: pd.DataFrame
) -> pd.DataFrame:
    """Return ``person_df`` with a ``person_weight`` column.

    Published UK microdata carries only ``household_weight`` at the household
    level, so a person's weight is the weight of their household. If
    ``person_weight`` is already present the frame is returned unchanged.
    """
    if "person_weight" in person_df.columns:
        return person_df

    _require_columns(person_df, ["person_household_id"], "person")
    _require_columns(household_df, ["household_id", "household_weight"], "household")

    person_df = person_df.merge(
        household_df[["household_id", "household_weight"]],
        left_on="person_household_id",
        right_on="household_id",
        how="left",
    )
    person_df = person_df.rename(columns={"household_weight": "person_weight"})
    return person_df.drop(columns=["household_id"])


def derive_benunit_weight(
    benunit_df: pd.DataFrame,
    person_df: pd.DataFrame,
    household_df: pd.DataFrame,
) -> pd.DataFrame:
    """Return ``benunit_df`` with a ``benunit_weight`` column.

    Benefit units map to households via the person frame. If ``benunit_weight``
    is already present the frame is returned unchanged.
    """
    if "benunit_weight" in benunit_df.columns:
        return benunit_df

    _require_columns(benunit_df, ["benunit_id"], "benunit")
    _require_columns(person_df, ["person_benunit_id", "person_household_id"], "person")
    _require_columns(household_df, ["household_id", "household_weight"], "household")

    benunit_household_map = person_df[
        ["person_benunit_id", "person_household_id"]
    ].drop_duplicates()
    benunit_df = benunit_df.merge(
        benunit_household_map,
        left_on="benunit_id",
        right_on="person_benunit_id",
        how="left",
    )
    benunit_df = benunit_df.merge(
        household_df[["household_id", "household_weight"]],
        left_on="person_household_id",
        right_on="household_id",
        how="left",
    )
    benunit_df = benunit_df.rename(columns={"household_weight": "benunit_weight"})
    return benunit_df.drop(
        columns=["person_benunit_id", "person_household_id", "household_id"],
        errors="ignore",
    )


class UKYearData(YearData):
    """Entity-level data for a single year."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    person: MicroDataFrame
    benunit: MicroDataFrame
    household: MicroDataFrame

    @property
    def entity_data(self) -> dict[str, MicroDataFrame]:
        """Return a dictionary of entity names to their data."""
        return {
            "person": self.person,
            "benunit": self.benunit,
            "household": self.household,
        }


class PolicyEngineUKDataset(Dataset):
    """UK dataset with multi-year entity-level data."""

    data: Optional[UKYearData] = None

    data_year: Optional[int] = None
    """Year of the observed data that ``data`` was projected from.

    policyengine-uk takes the first year of a dataset as observed data. It
    splits each person's reported State Pension against that year's
    legislated rates and scales the share to the simulated year's rates,
    which follow the triple lock. ``create_datasets`` records the source
    dataset's first year here. ``None`` means ``data`` is itself observed
    data for ``year``, as it is for a dataset built in memory.
    """

    data_year_data: Optional[UKYearData] = None
    """Entity tables of ``data_year``, when it comes before ``year``.

    ``run()`` projects them forward as policyengine-uk does in a direct run,
    and uses ``data`` for ``year`` itself. Without them, policyengine-uk
    would take the projected ``data`` as observed data for ``year`` and the
    State Pension would follow the CPI uprating of its reported amount
    instead of the triple lock.
    """

    metadata: dict[str, Any] = Field(default_factory=dict)
    """Records about how an output was calculated, such as the capital gains
    realisation response a run applied (see ``capital_gains_responses``).
    ``save()`` writes them into the file and ``load()`` reads them back.
    The ISA income contracts (``ISA_INCOME_CONTRACT_KEY`` and
    ``DATA_YEAR_ISA_INCOME_CONTRACT_KEY``) belong to the tables: ``load()``
    replaces them with the file's, removing any the file lacks, and a
    contract of None records nothing."""

    def model_post_init(self, __context):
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
        self._check_data_year()

    def _check_data_year(self) -> None:
        """Refuse a data year that cannot be the source of ``year``."""
        if self.data_year is None:
            if self.data_year_data is not None:
                raise ValueError(
                    "PolicyEngineUKDataset has data-year tables but no "
                    "data_year. Set data_year to the year they hold."
                )
            return
        if self.data_year > self.year:
            raise ValueError(
                f"PolicyEngineUKDataset data_year {self.data_year} is after "
                f"its year {self.year}; data can only be projected forward."
            )
        if self.data_year == self.year and self.data_year_data is not None:
            raise ValueError(
                f"PolicyEngineUKDataset year {self.year} is its data year, so "
                "`data` holds the observed tables and data_year_data must be "
                "None."
            )
        # An output records the data year its run anchored on, without the
        # tables.
        if (
            self.data_year < self.year
            and self.data is not None
            and self.data_year_data is None
            and not self.is_output_dataset
        ):
            raise ValueError(
                f"PolicyEngineUKDataset for {self.year} was projected from "
                f"{self.data_year} but has no data_year_data, so "
                "policyengine-uk cannot anchor the State Pension on the "
                "observed year. Pass the data year's tables, or set "
                "data_year=None to treat `data` as observed data."
            )

    def save(self) -> None:
        """Save dataset to HDF5 file.

        Converts object columns to categorical dtype to avoid slow pickle serialization.
        """
        if not self.filepath:
            raise ValueError(
                "Cannot save a PolicyEngineUKDataset with no filepath. This "
                "is an in-memory dataset (e.g. a region-scoped copy); set "
                "`.filepath` to a destination before calling save()."
            )
        filepath = Path(self.filepath)
        if not filepath.parent.exists():
            filepath.parent.mkdir(parents=True, exist_ok=True)

        from policyengine.tax_benefit_models.uk.capital_gains_responses import (
            RECORD_KEY,
            write_record,
        )

        with pd.HDFStore(filepath, mode="w") as store:
            _put_year_data(store, self.data)
            if self.data_year_data is not None:
                _put_year_data(store, self.data_year_data, DATA_YEAR_TABLE_PREFIX)
            if RECORD_KEY in self.metadata:
                write_record(store, self.metadata[RECORD_KEY])
            # A contract of None records nothing, so no key is written for it.
            for key, file_key in _ISA_INCOME_CONTRACT_FILE_KEYS.items():
                if self.metadata.get(key) is not None:
                    store.put(
                        file_key,
                        pd.Series([json.dumps(self.metadata[key], sort_keys=True)]),
                    )
            # Written last: its presence marks a complete file.
            if self.data_year is not None:
                store.put(DATA_YEAR_KEY, pd.Series([int(self.data_year)]))

    def load(self) -> None:
        """Load dataset from HDF5 file into this instance."""
        from policyengine.tax_benefit_models.uk.capital_gains_responses import (
            RECORD_KEY,
            read_record,
        )

        filepath = self.filepath
        with pd.HDFStore(filepath, mode="r") as store:
            keys = set(store.keys())
            self.data = _read_year_data(store)
            record = read_record(store)
            if record is not None:
                self.metadata[RECORD_KEY] = record
            # The contracts belong to the tables just read: a file without one
            # clears any contract an earlier load or the caller left here.
            for key, file_key in _ISA_INCOME_CONTRACT_FILE_KEYS.items():
                if f"/{file_key}" in keys:
                    self.metadata[key] = json.loads(store[file_key].iloc[0])
                else:
                    self.metadata.pop(key, None)
            self.data_year = (
                int(store[DATA_YEAR_KEY].iloc[0])
                if f"/{DATA_YEAR_KEY}" in keys
                else None
            )
            self.data_year_data = (
                _read_year_data(store, DATA_YEAR_TABLE_PREFIX)
                if f"/{DATA_YEAR_TABLE_PREFIX}person" in keys
                else None
            )
        self._check_data_year()

    def __repr__(self) -> str:
        if self.data is None:
            return f"<PolicyEngineUKDataset id={self.id} year={self.year} filepath={self.filepath} (not loaded)>"
        else:
            n_people = len(self.data.person)
            n_benunits = len(self.data.benunit)
            n_households = len(self.data.household)
            return f"<PolicyEngineUKDataset id={self.id} year={self.year} data_year={self.data_year} filepath={self.filepath} people={n_people} benunits={n_benunits} households={n_households}>"


def _put_year_data(store: pd.HDFStore, data: UKYearData, prefix: str = "") -> None:
    """Write one year's entity tables to an open HDF5 store.

    Object columns are stored as categoricals to avoid slow pickle
    serialization; ``format="table"`` supports categorical dtypes.
    """
    for name, frame in data.entity_data.items():
        frame = pd.DataFrame(frame)
        for column in frame.columns:
            if frame[column].dtype == "object":
                frame[column] = frame[column].astype("category")
        store.put(f"{prefix}{name}", frame, format="table")


def _read_year_data(store: pd.HDFStore, prefix: str = "") -> UKYearData:
    """Read one year's entity tables from an open HDF5 store."""
    person_df = store[f"{prefix}person"]
    benunit_df = store[f"{prefix}benunit"]
    household_df = store[f"{prefix}household"]
    # Published UK microdata carries only `household_weight`; derive the
    # person and benunit weights when the file does not already have them,
    # so a directly-supplied dataset behaves like one built by
    # `create_datasets`.
    benunit_df = derive_benunit_weight(benunit_df, person_df, household_df)
    person_df = derive_person_weight(person_df, household_df)
    return UKYearData(
        person=MicroDataFrame(person_df, weights="person_weight"),
        benunit=MicroDataFrame(benunit_df, weights="benunit_weight"),
        household=MicroDataFrame(household_df, weights="household_weight"),
    )


def _year_data_with_weights(year_dataset) -> UKYearData:
    """Return a policyengine-uk year's tables with person and benunit weights.

    policyengine-uk stores household weights only; each person and benefit
    unit takes its household's weight.
    """
    person_df = pd.DataFrame(year_dataset.person)
    benunit_df = pd.DataFrame(year_dataset.benunit)
    household_df = pd.DataFrame(year_dataset.household)
    benunit_df = derive_benunit_weight(benunit_df, person_df, household_df)
    person_df = derive_person_weight(person_df, household_df)
    return UKYearData(
        person=MicroDataFrame(person_df, weights="person_weight"),
        benunit=MicroDataFrame(benunit_df, weights="benunit_weight"),
        household=MicroDataFrame(household_df, weights="household_weight"),
    )


def _year_file_records_data_year(path: Path) -> bool:
    """Return whether a UK file records its data year (``DATA_YEAR_KEY``).

    A missing or unreadable file raises rather than reading as unrecorded.
    """
    with pd.HDFStore(path, mode="r") as store:
        return f"/{DATA_YEAR_KEY}" in store.keys()


def _year_file_missing_isa_income_contracts(path: Path, year: int) -> dict[str, int]:
    """Return the ISA income contracts a UK year file lacks for its tables.

    Maps each missing HDF5 key to the year of the tables it covers: ``year``
    for ``ISA_INCOME_CONTRACT_FILE_KEY``, and the file's data year for
    ``DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY``, which a file holding the data
    year's tables must record too. An empty dict means the file records every
    contract it needs. Callers run the data-year check first, so a file
    holding data-year tables records its data year. A missing or unreadable
    file raises rather than reading as unrecorded.
    """
    missing: dict[str, int] = {}
    with pd.HDFStore(path, mode="r") as store:
        keys = set(store.keys())
        if f"/{ISA_INCOME_CONTRACT_FILE_KEY}" not in keys:
            missing[ISA_INCOME_CONTRACT_FILE_KEY] = int(year)
        if (
            f"/{DATA_YEAR_TABLE_PREFIX}person" in keys
            and f"/{DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY}" not in keys
        ):
            missing[DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY] = int(
                store[DATA_YEAR_KEY].iloc[0]
            )
    return missing


def create_datasets(
    datasets: Optional[list[str]] = None,
    years: list[int] = [2026, 2027, 2028, 2029, 2030],
    data_folder: str = "./data",
    allow_unmanaged: bool = False,
) -> dict[str, PolicyEngineUKDataset]:
    dataset_requests: list[Optional[str]] = [None] if datasets is None else datasets
    result = {}
    for dataset in dataset_requests:
        source = materialize_dataset(
            "uk",
            dataset,
            allow_unmanaged=allow_unmanaged,
            data_dir=Path(data_folder),
        )
        dataset_stem = source.name
        from policyengine_uk import Microsimulation

        sim = Microsimulation(dataset=source.path)
        if not years:
            continue
        # policyengine-uk takes a dataset's first year as observed data and
        # projects the rest from it (see PolicyEngineUKDataset.data_year).
        # Each year file keeps that year and its tables, so a run of the
        # file anchors on the same observed year as a run of the source.
        data_year = int(min(sim.dataset.years))
        data_year_data = _year_data_with_weights(sim.dataset[data_year])
        for year in years:
            # policyengine-uk took ISA interest out of the savings interest of
            # these tables when it loaded the source; each year's contract
            # says so, and the year file keeps it with the tables.
            metadata = {
                ISA_INCOME_CONTRACT_KEY: dict(sim.dataset[year].isa_income_contract)
            }
            if int(year) > data_year:
                metadata[DATA_YEAR_ISA_INCOME_CONTRACT_KEY] = dict(
                    sim.dataset[data_year].isa_income_contract
                )
            uk_dataset = PolicyEngineUKDataset(
                id=f"{dataset_stem}_year_{year}",
                name=f"{dataset_stem}-year-{year}",
                description=f"UK Dataset for year {year} based on {dataset_stem}",
                filepath=f"{data_folder}/{dataset_stem}_year_{year}.h5",
                year=int(year),
                data=_year_data_with_weights(sim.dataset[year]),
                data_year=data_year,
                data_year_data=data_year_data if int(year) > data_year else None,
                metadata=metadata,
            )
            uk_dataset.save()

            dataset_key = f"{dataset_stem}_{year}"
            result[dataset_key] = uk_dataset

    return result


def load_datasets(
    datasets: Optional[list[str]] = None,
    years: list[int] = [2026, 2027, 2028, 2029, 2030],
    data_folder: str = "./data",
) -> dict[str, PolicyEngineUKDataset]:
    """Load UK year files written by ``create_datasets``.

    A year file without a recorded data year (``DATA_YEAR_KEY``) was written
    before policyengine.py kept the observed year its tables were projected
    from. policyengine-uk would take those projected tables as observed data
    and uprate the State Pension by CPI rather than the triple lock, so such
    a file is refused.

    A year file that lacks the ISA income contract of its tables
    (``ISA_INCOME_CONTRACT_FILE_KEY``), or of the data year's tables it holds
    (``DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY``), is refused too, as every
    year file written before policyengine.py kept the contracts is.
    policyengine-uk would read their savings interest as gross of ISA
    interest and take the ISA interest out a second time. The error names
    each missing key and the year of its tables.
    """
    if datasets is None:
        datasets = [get_release_manifest("uk").default_dataset]
    result = {}
    for dataset in datasets:
        resolved_dataset = resolve_dataset_reference("uk", dataset)
        dataset_stem = dataset_logical_name(resolved_dataset)
        for year in years:
            filepath = f"{data_folder}/{dataset_stem}_year_{year}.h5"
            if Path(filepath).exists() and not _year_file_records_data_year(
                Path(filepath)
            ):
                raise ValueError(
                    f"UK year file {filepath} has no recorded data year, so it "
                    "was written before policyengine.py kept the observed year "
                    "its tables were projected from. policyengine-uk would "
                    "take the projected tables as observed data and uprate the "
                    "State Pension by CPI rather than the triple lock. "
                    "Regenerate it with ensure_datasets() or create_datasets()."
                )
            if Path(filepath).exists() and (
                missing := _year_file_missing_isa_income_contracts(Path(filepath), year)
            ):
                tables = " or ".join(
                    f"its {tables_year} tables ({file_key})"
                    for file_key, tables_year in missing.items()
                )
                raise ValueError(
                    f"UK year file {filepath} has no recorded ISA income "
                    f"contract for {tables}. policyengine-uk would read their "
                    "savings interest as including ISA interest and take the "
                    "ISA interest out a second time. create_datasets() records "
                    "a contract for each set of tables a year file holds, and "
                    "year files written before policyengine.py kept the "
                    "contracts have none. Regenerate it with ensure_datasets() "
                    "or create_datasets()."
                )
            # Constructing with a filepath loads the file.
            uk_dataset = PolicyEngineUKDataset(
                name=f"{dataset_stem}-year-{year}",
                description=f"UK Dataset for year {year} based on {dataset_stem}",
                filepath=filepath,
                year=int(year),
            )

            dataset_key = f"{dataset_stem}_{year}"
            result[dataset_key] = uk_dataset

    return result


def ensure_datasets(
    datasets: Optional[list[str]] = None,
    years: list[int] = [2026, 2027, 2028, 2029, 2030],
    data_folder: str = "./data",
    allow_unmanaged: bool = False,
) -> dict[str, PolicyEngineUKDataset]:
    """Ensure datasets exist, loading if available or creating if not.

    Year files without a recorded data year were written before
    policyengine.py kept the observed year their tables were projected from,
    and year files that lack an ISA income contract for their tables would
    have their ISA interest taken out twice (see ``load_datasets``), so they
    are created again rather than loaded.

    Args:
        datasets: List of HuggingFace dataset paths
        years: List of years to load/create data for
        data_folder: Directory containing or to save the dataset files

    Returns:
        Dictionary mapping dataset keys to PolicyEngineUKDataset objects
    """
    if datasets is None:
        datasets = [get_release_manifest("uk").default_dataset]

    # Check if all dataset files exist
    all_exist = True
    for dataset in datasets:
        resolved_dataset = resolve_dataset_reference("uk", dataset)
        dataset_stem = dataset_logical_name(resolved_dataset)
        for year in years:
            filepath = Path(f"{data_folder}/{dataset_stem}_year_{year}.h5")
            # A year file without a recorded data year would run as observed
            # data, and one without a recorded ISA income contract would have
            # its ISA interest taken out twice, so it is regenerated rather
            # than reused.
            if (
                not filepath.exists()
                or not _year_file_records_data_year(filepath)
                or _year_file_missing_isa_income_contracts(filepath, year)
            ):
                all_exist = False
                break
        if not all_exist:
            break

    if all_exist:
        return load_datasets(datasets=datasets, years=years, data_folder=data_folder)
    else:
        return create_datasets(
            datasets=datasets,
            years=years,
            data_folder=data_folder,
            allow_unmanaged=allow_unmanaged,
        )
