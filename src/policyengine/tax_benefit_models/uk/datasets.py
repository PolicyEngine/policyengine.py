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
ISA_INCOME_CONTRACT_KEY = "isa_income_contract"
DATA_YEAR_ISA_INCOME_CONTRACT_KEY = "data_year_isa_income_contract"
ISA_INCOME_CONTRACT_FILE_KEY = "policyengine_uk_isa_income_contract"
DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY = "policyengine_uk_data_year_isa_income_contract"
UK_YEAR_FILE_CACHE_VERSION = 2
UK_YEAR_FILE_CACHE_VERSION_FILE_KEY = "policyengine_uk_year_file_cache_version"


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
    ``save()`` writes them into the file and ``load()`` reads them back."""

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
            if ISA_INCOME_CONTRACT_KEY in self.metadata:
                store.put(
                    ISA_INCOME_CONTRACT_FILE_KEY,
                    pd.Series(
                        [
                            json.dumps(
                                self.metadata[ISA_INCOME_CONTRACT_KEY], sort_keys=True
                            )
                        ]
                    ),
                )
            if DATA_YEAR_ISA_INCOME_CONTRACT_KEY in self.metadata:
                store.put(
                    DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY,
                    pd.Series(
                        [
                            json.dumps(
                                self.metadata[DATA_YEAR_ISA_INCOME_CONTRACT_KEY],
                                sort_keys=True,
                            )
                        ]
                    ),
                )
            # Written last: its presence marks a complete file.
            if self.data_year is not None:
                store.put(
                    UK_YEAR_FILE_CACHE_VERSION_FILE_KEY,
                    pd.Series([int(UK_YEAR_FILE_CACHE_VERSION)]),
                )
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
            if f"/{ISA_INCOME_CONTRACT_FILE_KEY}" in keys:
                self.metadata[ISA_INCOME_CONTRACT_KEY] = json.loads(
                    store[ISA_INCOME_CONTRACT_FILE_KEY].iloc[0]
                )
            if f"/{DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY}" in keys:
                self.metadata[DATA_YEAR_ISA_INCOME_CONTRACT_KEY] = json.loads(
                    store[DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY].iloc[0]
                )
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
    return UKYearData(
        person=MicroDataFrame(store[f"{prefix}person"], weights="person_weight"),
        benunit=MicroDataFrame(store[f"{prefix}benunit"], weights="benunit_weight"),
        household=MicroDataFrame(
            store[f"{prefix}household"], weights="household_weight"
        ),
    )


def _year_data_with_weights(year_dataset) -> UKYearData:
    """Return a policyengine-uk year's tables with person and benunit weights.

    policyengine-uk stores household weights only; each person and benefit
    unit takes its household's weight.
    """
    # Convert to pandas DataFrames and add weight columns
    person_df = pd.DataFrame(year_dataset.person)
    benunit_df = pd.DataFrame(year_dataset.benunit)
    household_df = pd.DataFrame(year_dataset.household)

    # Map household weights to person and benunit levels using ID-format-tolerant
    # many-to-one matching so format drift (e.g. "2" vs "0002") never drops weights.
    import numpy as np

    hh_ids = household_df["household_id"].to_numpy()
    hh_weights = household_df["household_weight"].to_numpy(dtype=float)
    p_hh_pos = _match_id_positions(
        hh_ids, person_df["person_household_id"].to_numpy(), many_to_one=True
    )
    if len(hh_weights) > 0:
        person_df["person_weight"] = np.where(
            p_hh_pos >= 0,
            hh_weights[np.clip(p_hh_pos, 0, len(hh_weights) - 1)],
            np.nan,
        )
    else:
        person_df["person_weight"] = np.full(len(person_df), np.nan, dtype=float)

    bu_ids = benunit_df["benunit_id"].to_numpy()
    p_bu_pos = _match_id_positions(
        bu_ids, person_df["person_benunit_id"].to_numpy(), many_to_one=True
    )
    bu_weights = np.full(len(benunit_df), np.nan, dtype=float)
    p_weights = person_df["person_weight"].to_numpy(dtype=float)
    for p_i, bu_i in enumerate(p_bu_pos.tolist()):
        if bu_i >= 0 and np.isnan(bu_weights[bu_i]):
            bu_weights[bu_i] = p_weights[p_i]
    benunit_df["benunit_weight"] = bu_weights
    return UKYearData(
        person=MicroDataFrame(person_df, weights="person_weight"),
        benunit=MicroDataFrame(benunit_df, weights="benunit_weight"),
        household=MicroDataFrame(household_df, weights="household_weight"),
    )


def _str_id_key(val: Any) -> str:
    """Decode bytes/np.bytes_ to UTF-8 str for unmatched string-stage ID matching."""
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    try:
        import numpy as np

        if isinstance(val, np.bytes_):
            return val.decode("utf-8", errors="replace")
    except Exception:
        pass
    return str(val)


def _normalize_id_key(val: Any) -> Any:
    """Normalize numeric/string entity IDs so '001', '1', 1, and 1.0 match."""
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8", errors="replace")
    else:
        try:
            import numpy as np

            if isinstance(val, np.bytes_):
                val = val.decode("utf-8", errors="replace")
        except Exception:
            pass
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
        try:
            f = float(s)
            if f.is_integer():
                return int(f)
        except ValueError:
            pass
        return s
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, float):
        return int(val) if val.is_integer() else val
    try:
        return int(val)
    except (TypeError, ValueError):
        return str(val).strip()


def _match_id_positions(source_ids: Any, target_ids: Any, *, many_to_one: bool = False):
    """Match target IDs against source IDs: exact first, then unmatched str, then unmatched norm.

    When ``many_to_one=True`` (e.g. matching person foreign keys to group IDs),
    multiple target entries may map to the same source row as long as the
    matched source key is unique among all source rows.
    """
    import numpy as np

    src_list = (
        list(source_ids)
        if isinstance(source_ids, (list, tuple))
        else np.asarray(source_ids).tolist()
    )
    tgt_list = (
        list(target_ids)
        if isinstance(target_ids, (list, tuple))
        else np.asarray(target_ids).tolist()
    )
    src_idx = pd.Index(src_list)
    positions = (
        src_idx.get_indexer(tgt_list).copy()
        if src_idx.is_unique
        else np.full(len(tgt_list), -1, dtype=int)
    )
    if not (positions < 0).any():
        return positions
    if many_to_one:
        rem_src = list(range(len(src_list)))
    else:
        used_src = set(positions[positions >= 0].tolist())
        rem_src = [i for i in range(len(src_list)) if i not in used_src]
    rem_tgt = [j for j, p in enumerate(positions.tolist()) if p < 0]
    if rem_src and rem_tgt:
        src_str_by_key: dict[str, list[int]] = {}
        for i in rem_src:
            src_str_by_key.setdefault(_str_id_key(src_list[i]), []).append(i)
        tgt_raw_by_str: dict[str, set] = {}
        if not many_to_one:
            for j in rem_tgt:
                v = tgt_list[j]
                tgt_raw_by_str.setdefault(_str_id_key(v), set()).add(v)
        for j in rem_tgt:
            s_val = _str_id_key(tgt_list[j])
            cands = src_str_by_key.get(s_val)
            if (
                cands
                and len(cands) == 1
                and (many_to_one or len(tgt_raw_by_str.get(s_val, ())) == 1)
            ):
                positions[j] = cands[0]
    if not (positions < 0).any():
        return positions
    if many_to_one:
        rem_src = list(range(len(src_list)))
    else:
        used_src = set(positions[positions >= 0].tolist())
        rem_src = [i for i in range(len(src_list)) if i not in used_src]
    rem_tgt = [j for j, p in enumerate(positions.tolist()) if p < 0]
    if rem_src and rem_tgt:
        src_norm_by_key: dict = {}
        for i in rem_src:
            src_norm_by_key.setdefault(_normalize_id_key(src_list[i]), []).append(i)
        tgt_raw_by_norm: dict = {}
        if not many_to_one:
            for j in rem_tgt:
                v = tgt_list[j]
                tgt_raw_by_norm.setdefault(_normalize_id_key(v), set()).add(v)
        for j in rem_tgt:
            n_val = _normalize_id_key(tgt_list[j])
            cands = src_norm_by_key.get(n_val)
            if (
                cands
                and len(cands) == 1
                and (many_to_one or len(tgt_raw_by_norm.get(n_val, ())) == 1)
            ):
                positions[j] = cands[0]
    return positions


def _year_file_records_data_year(path: Path) -> bool:
    """Return whether a UK file records its data year (``DATA_YEAR_KEY``).

    A missing or unreadable file raises rather than reading as unrecorded.
    """
    with pd.HDFStore(path, mode="r") as store:
        return f"/{DATA_YEAR_KEY}" in store.keys()


def _year_file_records_isa_income_contract(path: Path) -> bool:
    """Return whether a UK file records its ISA income representation contract."""
    with pd.HDFStore(path, mode="r") as store:
        return f"/{ISA_INCOME_CONTRACT_FILE_KEY}" in store.keys()


def _year_file_matches_cache_version(path: Path) -> bool:
    """Return whether a UK file matches the current year-file cache schema version."""
    with pd.HDFStore(path, mode="r") as store:
        if f"/{UK_YEAR_FILE_CACHE_VERSION_FILE_KEY}" not in store.keys():
            return False
        return (
            int(store[UK_YEAR_FILE_CACHE_VERSION_FILE_KEY].iloc[0])
            == UK_YEAR_FILE_CACHE_VERSION
        )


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
            year_data = _year_data_with_weights(sim.dataset[year])
            if (
                int(year) > data_year
                and any(data_year < int(y) < int(year) for y in sim.dataset.years)
                and "oa_code" in sim.tax_benefit_system.variables
            ):
                import numpy as np

                eff_oa = np.asarray(sim.calculate("oa_code", int(year)), dtype=str)
                hh_df = year_data.household
                if len(eff_oa) == len(hh_df) and len(eff_oa) > 0:
                    if "household_id" in hh_df.columns:
                        pops = getattr(sim, "populations", None) or {}
                        if "household" in pops and len(pops["household"].ids) == len(
                            eff_oa
                        ):
                            sim_hh_ids = np.asarray(pops["household"].ids)
                        elif "household_id" in sim.tax_benefit_system.variables:
                            sim_hh_ids = np.asarray(
                                sim.calculate("household_id", int(year))
                            )
                        else:
                            sim_hh_ids = None
                        if sim_hh_ids is not None and len(sim_hh_ids) == len(eff_oa):
                            src_list = sim_hh_ids.tolist()
                            tgt_list = hh_df["household_id"].to_numpy().tolist()
                            src_idx = pd.Index(src_list)
                            pos = (
                                src_idx.get_indexer(tgt_list).copy()
                                if src_idx.is_unique
                                else np.full(len(tgt_list), -1, dtype=int)
                            )
                            if (pos < 0).any():
                                used_s = set(pos[pos >= 0].tolist())
                                rem_s = [
                                    i for i in range(len(src_list)) if i not in used_s
                                ]
                                rem_t = [j for j, p in enumerate(pos.tolist()) if p < 0]
                                s_by_str: dict[str, list[int]] = {}
                                for i in rem_s:
                                    s_by_str.setdefault(
                                        _str_id_key(src_list[i]), []
                                    ).append(i)
                                t_raw_str: dict[str, set] = {}
                                for j in rem_t:
                                    t_raw_str.setdefault(
                                        _str_id_key(tgt_list[j]), set()
                                    ).add(tgt_list[j])
                                for j in rem_t:
                                    sv = _str_id_key(tgt_list[j])
                                    cands = s_by_str.get(sv)
                                    if (
                                        cands
                                        and len(cands) == 1
                                        and len(t_raw_str.get(sv, ())) == 1
                                    ):
                                        pos[j] = cands[0]
                            if (pos < 0).any():
                                used_s = set(pos[pos >= 0].tolist())
                                rem_s = [
                                    i for i in range(len(src_list)) if i not in used_s
                                ]
                                rem_t = [j for j, p in enumerate(pos.tolist()) if p < 0]
                                s_by_norm: dict = {}
                                for i in rem_s:
                                    s_by_norm.setdefault(
                                        _normalize_id_key(src_list[i]), []
                                    ).append(i)
                                t_raw_norm: dict = {}
                                for j in rem_t:
                                    t_raw_norm.setdefault(
                                        _normalize_id_key(tgt_list[j]), set()
                                    ).add(tgt_list[j])
                                for j in rem_t:
                                    nv = _normalize_id_key(tgt_list[j])
                                    cands = s_by_norm.get(nv)
                                    if (
                                        cands
                                        and len(cands) == 1
                                        and len(t_raw_norm.get(nv, ())) == 1
                                    ):
                                        pos[j] = cands[0]
                            if (pos >= 0).all():
                                eff_oa_aligned = eff_oa[pos].tolist()
                            else:
                                eff_oa_aligned = eff_oa.tolist()
                        else:
                            eff_oa_aligned = eff_oa.tolist()
                    else:
                        eff_oa_aligned = eff_oa.tolist()
                    if "oa_code" in hh_df.columns:
                        existing_oas = [
                            ""
                            if pd.isna(v)
                            else (
                                v.decode("utf-8") if isinstance(v, bytes) else str(v)
                            ).strip()
                            for v in hh_df["oa_code"].to_numpy().tolist()
                        ]
                        merged_oas = [
                            (cur.upper() if cur and cur.upper() != "UNKNOWN" else eff)
                            for cur, eff in zip(existing_oas, eff_oa_aligned)
                        ]
                        hh_df["oa_code"] = np.array(merged_oas, dtype=object)
                    else:
                        hh_df["oa_code"] = np.array(eff_oa_aligned, dtype=object)
            intervening_years = (
                [int(y) for y in sim.dataset.years if data_year < int(y) < int(year)]
                if int(year) > data_year
                else []
            )
            sidecar_years = [int(y) for y in sim.dataset.years if int(y) <= int(year)]
            has_intervening_detail = any(
                "non_cash_isa_cash_interest" in sim.dataset[y].person.columns
                for y in intervening_years
            )
            has_intervening_isa_total = any(
                any(
                    col in sim.dataset[y].person.columns
                    for col in (
                        "individual_savings_account_interest_income",
                        "tax_free_savings_income",
                    )
                )
                for y in intervening_years
            )
            has_sidecar_isa = any(
                getattr(sim.dataset[y], "_inherited_isa", None) is not None
                for y in sidecar_years
            )
            if has_intervening_detail or has_intervening_isa_total or has_sidecar_isa:
                p_df = year_data.person
                if len(p_df) > 0:
                    import numpy as np

                    def _materialize_intervening_person_col(col_name: str) -> None:
                        if col_name not in sim.tax_benefit_system.variables:
                            return
                        eff_vals = np.asarray(
                            sim.calculate(col_name, int(year)),
                            dtype=float,
                        )
                        if len(eff_vals) != len(p_df):
                            return
                        if "person_id" in p_df.columns:
                            pops_p = getattr(sim, "populations", None) or {}
                            if "person" in pops_p and len(pops_p["person"].ids) == len(
                                eff_vals
                            ):
                                sim_p_ids = np.asarray(pops_p["person"].ids)
                            elif "person_id" in sim.tax_benefit_system.variables:
                                sim_p_ids = np.asarray(
                                    sim.calculate("person_id", int(year))
                                )
                            else:
                                sim_p_ids = None
                            if sim_p_ids is not None and len(sim_p_ids) == len(
                                eff_vals
                            ):
                                src_p = sim_p_ids.tolist()
                                tgt_p = p_df["person_id"].to_numpy().tolist()
                                src_idx_p = pd.Index(src_p)
                                pos_p = (
                                    src_idx_p.get_indexer(tgt_p).copy()
                                    if src_idx_p.is_unique
                                    else np.full(len(tgt_p), -1, dtype=int)
                                )
                                if (pos_p < 0).any():
                                    used_p = set(pos_p[pos_p >= 0].tolist())
                                    rem_sp = [
                                        i for i in range(len(src_p)) if i not in used_p
                                    ]
                                    rem_tp = [
                                        j
                                        for j, pv in enumerate(pos_p.tolist())
                                        if pv < 0
                                    ]
                                    sp_str: dict[str, list[int]] = {}
                                    for i in rem_sp:
                                        sp_str.setdefault(
                                            _str_id_key(src_p[i]), []
                                        ).append(i)
                                    tp_raw_str: dict[str, set] = {}
                                    for j in rem_tp:
                                        tp_raw_str.setdefault(
                                            _str_id_key(tgt_p[j]), set()
                                        ).add(tgt_p[j])
                                    for j in rem_tp:
                                        sv = _str_id_key(tgt_p[j])
                                        cands = sp_str.get(sv)
                                        if (
                                            cands
                                            and len(cands) == 1
                                            and len(tp_raw_str.get(sv, ())) == 1
                                        ):
                                            pos_p[j] = cands[0]
                                if (pos_p < 0).any():
                                    used_p = set(pos_p[pos_p >= 0].tolist())
                                    rem_sp = [
                                        i for i in range(len(src_p)) if i not in used_p
                                    ]
                                    rem_tp = [
                                        j
                                        for j, pv in enumerate(pos_p.tolist())
                                        if pv < 0
                                    ]
                                    sp_norm: dict = {}
                                    for i in rem_sp:
                                        sp_norm.setdefault(
                                            _normalize_id_key(src_p[i]), []
                                        ).append(i)
                                    tp_raw_norm: dict = {}
                                    for j in rem_tp:
                                        tp_raw_norm.setdefault(
                                            _normalize_id_key(tgt_p[j]), set()
                                        ).add(tgt_p[j])
                                    for j in rem_tp:
                                        nv = _normalize_id_key(tgt_p[j])
                                        cands = sp_norm.get(nv)
                                        if (
                                            cands
                                            and len(cands) == 1
                                            and len(tp_raw_norm.get(nv, ())) == 1
                                        ):
                                            pos_p[j] = cands[0]
                                if (pos_p >= 0).all():
                                    p_df[col_name] = np.asarray(
                                        eff_vals[pos_p], dtype=float
                                    )
                                    return
                        p_df[col_name] = eff_vals

                    if (
                        "non_cash_isa_cash_interest" not in p_df.columns
                        and has_intervening_detail
                    ):
                        _materialize_intervening_person_col(
                            "non_cash_isa_cash_interest"
                        )
                    has_cur_isa = any(
                        col in p_df.columns
                        for col in (
                            "individual_savings_account_interest_income",
                            "non_cash_isa_cash_interest",
                            "tax_free_savings_income",
                        )
                    )
                    if (
                        not has_cur_isa
                        and (has_intervening_isa_total or has_sidecar_isa)
                    ) or (
                        "individual_savings_account_interest_income" not in p_df.columns
                        and "tax_free_savings_income" not in p_df.columns
                        and has_intervening_isa_total
                    ):
                        _materialize_intervening_person_col(
                            "individual_savings_account_interest_income"
                        )
            uk_metadata: dict[str, Any] = {}
            year_isa_contract = getattr(sim.dataset[year], "isa_income_contract", None)
            if year_isa_contract is not None:
                uk_metadata[ISA_INCOME_CONTRACT_KEY] = dict(year_isa_contract)
            if int(year) > data_year:
                data_year_isa_contract = getattr(
                    sim.dataset[data_year], "isa_income_contract", None
                )
                if data_year_isa_contract is not None:
                    uk_metadata[DATA_YEAR_ISA_INCOME_CONTRACT_KEY] = dict(
                        data_year_isa_contract
                    )
            uk_dataset = PolicyEngineUKDataset(
                id=f"{dataset_stem}_year_{year}",
                name=f"{dataset_stem}-year-{year}",
                description=f"UK Dataset for year {year} based on {dataset_stem}",
                filepath=f"{data_folder}/{dataset_stem}_year_{year}.h5",
                year=int(year),
                data=year_data,
                data_year=data_year,
                data_year_data=data_year_data if int(year) > data_year else None,
                metadata=uk_metadata,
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
    """
    if datasets is None:
        datasets = [get_release_manifest("uk").default_dataset]
    result = {}
    for dataset in datasets:
        resolved_dataset = resolve_dataset_reference("uk", dataset)
        dataset_stem = dataset_logical_name(resolved_dataset)
        for year in years:
            filepath = f"{data_folder}/{dataset_stem}_year_{year}.h5"
            if Path(filepath).exists() and (
                not _year_file_records_data_year(Path(filepath))
                or not _year_file_records_isa_income_contract(Path(filepath))
                or not _year_file_matches_cache_version(Path(filepath))
            ):
                raise ValueError(
                    f"UK year file {filepath} has no recorded data year, ISA "
                    "income representation contract, or current cache schema version, "
                    "so it was written by an older policyengine.py cache format. "
                    "Regenerate it with ensure_datasets() or create_datasets()."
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
    policyengine.py kept the observed year their tables were projected from
    (see ``load_datasets``), so they are created again rather than loaded.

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
            # A year file without a recorded data year or ISA income contract
            # would run with wrong pension projection or double-subtracted ISA,
            # so it is regenerated rather than reused.
            if (
                not filepath.exists()
                or not _year_file_records_data_year(filepath)
                or not _year_file_records_isa_income_contract(filepath)
                or not _year_file_matches_cache_version(filepath)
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
