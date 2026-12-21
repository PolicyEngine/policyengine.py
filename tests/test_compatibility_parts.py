"""Tests for loading a compatibility check's large file a part at a time."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pandas as pd
import pytest

from policyengine.provenance import compatibility_parts, compatibility_probe
from policyengine.provenance.compatibility_parts import (
    load_every_part,
    load_part,
    part_count,
    stored_household_ids,
    write_households,
)
from policyengine.provenance.compatibility_probe import (
    CompatibilityProbeError,
    household_ids_sha256,
    run_probe,
    sample_household_ids,
)
from policyengine.provenance.regional_input_surface import UK_ENTITIES, US_ENTITIES

HOUSEHOLDS = 9


def us_tables() -> dict[str, pd.DataFrame]:
    """Two people per household, who share every unit but the marital one.

    The people are not in household order, as in the real local-area file."""
    household_ids = np.arange(1, HOUSEHOLDS + 1)
    people_household_ids = np.tile(household_ids, 2)
    person_ids = np.arange(1, 2 * HOUSEHOLDS + 1)
    tables = {
        "person": pd.DataFrame(
            {
                "person_id": person_ids,
                "person_household_id": people_household_ids,
                "person_tax_unit_id": people_household_ids + 100,
                "person_spm_unit_id": people_household_ids + 200,
                "person_family_id": people_household_ids + 300,
                "person_marital_unit_id": person_ids + 400,
                "employment_income": person_ids * 1_000.0,
                "age": person_ids.astype("int8"),
                "is_disabled": person_ids % 2 == 0,
                "occupation": [f"job {person_id}" for person_id in person_ids],
            }
        ),
        "household": pd.DataFrame(
            {"household_id": household_ids, "household_weight": household_ids * 10.0}
        ),
        "marital_unit": pd.DataFrame({"marital_unit_id": person_ids + 400}),
    }
    for entity, offset in (("tax_unit", 100), ("spm_unit", 200), ("family", 300)):
        tables[entity] = pd.DataFrame({f"{entity}_id": household_ids + offset})
    return tables


def write_us_source(path, *, table_format="fixed", tables=None) -> Path:
    with pd.HDFStore(path, mode="w") as store:
        for entity, table in (tables or us_tables()).items():
            store.put(entity, table, format=table_format)
        store.put("_time_period", pd.Series([2024]), format="table")
    return path


@pytest.fixture
def three_parts(monkeypatch):
    monkeypatch.setattr(
        compatibility_parts,
        "part_count",
        lambda source, country: 3,
    )


# ── Writing some of a file's households ───────────────────────────────────


@pytest.mark.parametrize("table_format", ["fixed", "table"])
def test_a_written_file_holds_its_households_and_everyone_in_them(
    tmp_path, table_format
):
    source = write_us_source(tmp_path / "source.h5", table_format=table_format)
    destination = tmp_path / "some" / "source.h5"

    rows = write_households(source, destination, US_ENTITIES, [2, 5, 9])

    original = us_tables()
    people = original["person"]
    kept_people = people[people["person_household_id"].isin([2, 5, 9])]
    with pd.HDFStore(destination, mode="r") as store:
        for entity in US_ENTITIES:
            linked_ids = kept_people[
                "person_id" if entity == "person" else f"person_{entity}_id"
            ]
            table = original[entity]
            expected = table[table[f"{entity}_id"].isin(linked_ids)]
            pd.testing.assert_frame_equal(
                store[entity], expected.reset_index(drop=True)
            )
            assert rows[f"/{entity}"].written.rows == len(expected)
            assert rows[f"/{entity}"].stored.rows == len(table)


# Nine rows a read ends exactly at the end of the household table.
@pytest.mark.parametrize("rows_per_read", [4, HOUSEHOLDS])
def test_a_long_table_is_read_a_slice_at_a_time(tmp_path, monkeypatch, rows_per_read):
    source = write_us_source(tmp_path / "source.h5")
    rows_read = []
    select = pd.HDFStore.select

    def recording_select(store, key, *args, **kwargs):
        rows = select(store, key, *args, **kwargs)
        rows_read.append(len(rows))
        return rows

    monkeypatch.setattr(compatibility_parts, "ROWS_PER_READ", rows_per_read)
    monkeypatch.setattr(pd.HDFStore, "select", recording_select)
    destination = tmp_path / "some.h5"

    write_households(source, destination, US_ENTITIES, [2, 5, 9])

    assert max(rows_read) == rows_per_read
    with pd.HDFStore(destination, mode="r") as store:
        assert store["household"]["household_id"].tolist() == [2, 5, 9]
        assert sorted(store["person"]["person_household_id"]) == [2, 2, 5, 5, 9, 9]


def test_a_written_file_keeps_each_tables_format_and_indexed_columns(tmp_path):
    source = tmp_path / "source.h5"
    with pd.HDFStore(source, mode="w") as store:
        for entity, table in us_tables().items():
            if entity == "person":
                store.put(entity, table, format="fixed")
            else:
                store.put(entity, table, format="table", data_columns=[f"{entity}_id"])
        store.put("_time_period", pd.Series([2024]), format="table")
    destination = tmp_path / "some.h5"

    write_households(source, destination, US_ENTITIES, [2, 5, 9])

    with (
        pd.HDFStore(source, mode="r") as stored,
        pd.HDFStore(destination, mode="r") as written,
    ):
        for entity in US_ENTITIES:
            stored_table = stored.get_storer(entity)
            written_table = written.get_storer(entity)
            assert written_table.is_table == stored_table.is_table, entity
            if stored_table.is_table:
                assert written_table.data_columns == [f"{entity}_id"]


def test_a_written_file_keeps_the_files_metadata(tmp_path):
    source = write_us_source(tmp_path / "source.h5")
    with h5py.File(source, "r+") as file:
        file.attrs["isa_income_contract"] = '{"version": 1}'
        file["_time_period"].attrs["energy_price_basis"] = "2024"
        file["renames_record"] = "{}"
    destination = tmp_path / "some.h5"

    write_households(source, destination, US_ENTITIES, [2])

    with pd.HDFStore(destination, mode="r") as store:
        assert store["_time_period"].tolist() == [2024]
    with h5py.File(destination, "r") as file:
        assert file.attrs["isa_income_contract"] == '{"version": 1}'
        assert file["_time_period"].attrs["energy_price_basis"] == "2024"
        assert file["renames_record"][()] == b"{}"


def test_a_file_with_several_years_keeps_the_same_households_in_each(tmp_path):
    source = tmp_path / "source.h5"
    household_ids = [float(household_id) for household_id in range(1, 5)]
    with pd.HDFStore(source, mode="w") as store:
        for year in (2025, 2024):
            store[f"household/{year}"] = pd.DataFrame({"household_id": household_ids})
            store[f"benunit/{year}"] = pd.DataFrame({"benunit_id": household_ids})
            store[f"person/{year}"] = pd.DataFrame(
                {
                    "person_id": household_ids,
                    "person_benunit_id": household_ids,
                    "person_household_id": household_ids,
                }
            )
    destination = tmp_path / "some.h5"

    assert stored_household_ids(source, UK_ENTITIES) == household_ids
    write_households(source, destination, UK_ENTITIES, [2, 4])

    with pd.HDFStore(destination, mode="r") as store:
        for year in (2024, 2025):
            for entity in UK_ENTITIES:
                assert store[f"{entity}/{year}"][f"{entity}_id"].tolist() == [2.0, 4.0]


# ── How many parts ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("size", "parts"),
    # The US national file, the limit, one byte more, and the US local-area file.
    [(830, 1), (1_500, 1), (1_501, 2), (13_300, 9)],
)
def test_only_a_file_over_the_limit_is_split(tmp_path, monkeypatch, size, parts):
    source = write_us_source(tmp_path / "source.h5")
    monkeypatch.setattr(
        compatibility_parts, "PART_BYTES", source.stat().st_size * 1_500 / size
    )

    assert part_count(source, "us") == parts


def test_the_limit_is_one_and_a_half_gigabytes():
    assert compatibility_parts.PART_BYTES == 1_500_000_000


def test_a_us_file_in_the_core_layout_is_never_split(tmp_path, monkeypatch):
    """It has no table of each entity to take households from."""
    source = tmp_path / "source.h5"
    with h5py.File(source, "w") as file:
        file["person_id/2024"] = [1, 2, 3]
        file["household_id/2024"] = [10, 20, 30]
    monkeypatch.setattr(compatibility_parts, "PART_BYTES", 1)

    assert part_count(source, "us") == 1


# ── Loading one part ──────────────────────────────────────────────────────


def part_request(tmp_path, source, part, parts=3, **changes):
    return {
        "country": "us",
        "path": str(source),
        "year": 2024,
        "part": part,
        "parts": parts,
        "folder": str(tmp_path / "parts" / str(part)),
        "result_path": str(tmp_path / f"part_{part}.json"),
        **changes,
    }


def reading_loader(loaded, change=lambda household: household):
    """A stand-in for .py's loader that records the households it was given."""

    def create_datasets(datasets, years, data_folder, allow_unmanaged):
        assert years == [2024] and allow_unmanaged is True
        (path,) = datasets
        assert Path(path).name == "source.h5"
        household = pd.read_hdf(path, "household")
        loaded.append(household["household_id"].tolist())
        (Path(data_folder) / "source_year_2024.h5").write_text("year file")
        return {
            "source_2024": SimpleNamespace(
                data=SimpleNamespace(household=change(household))
            )
        }

    return create_datasets


def test_each_household_is_loaded_in_exactly_one_part(tmp_path):
    source = write_us_source(tmp_path / "source.h5")
    loaded = []

    results = [
        load_part(
            part_request(tmp_path, source, part, parts=4),
            load_country=lambda country: (reading_loader(loaded), None),
        )
        for part in range(1, 5)
    ]

    assert sorted(household for part in loaded for household in part) == list(
        range(1, HOUSEHOLDS + 1)
    )
    # None is much larger than the others, so the limit holds for each.
    assert sorted(len(part) for part in loaded) == [2, 2, 2, 3]
    assert [result["tables"]["/household"].written.rows for result in results] == [
        len(part) for part in loaded
    ]
    # The disk holds one part at a time.
    assert [path for path in (tmp_path / "parts").rglob("*") if path.is_file()] == []


def test_a_part_shows_its_progress_before_and_after_it_is_loaded(
    tmp_path, monkeypatch, capsys
):
    """A machine that runs out of memory or disk while it loads is lost, and
    then the log holds only what was shown before."""
    source = write_us_source(tmp_path / "source.h5")
    folder = tmp_path / "parts" / "1"
    free_bytes = iter([98_400_000_000, 95_200_000_000])

    def disk_usage(path):
        # While the part, and then its year file, take up space.
        assert path == folder and (folder / "source.h5").is_file()
        return SimpleNamespace(free=next(free_bytes))

    monkeypatch.setattr(compatibility_parts.shutil, "disk_usage", disk_usage)
    shown_before_loading = []

    def load_country(country):
        shown_before_loading.extend(capsys.readouterr().out.splitlines())
        return reading_loader([]), None

    load_part(part_request(tmp_path, source, 1), load_country=load_country)

    (written,) = shown_before_loading
    (loaded,) = capsys.readouterr().out.splitlines()
    assert written.startswith("source.h5, part 1 of 3, 3 households, written: ")
    assert loaded.startswith("source.h5, part 1 of 3, 3 households, loaded: ")
    assert "98.4 GB of disk free" in written and "95.2 GB of disk free" in loaded
    for progress in (written, loaded):
        assert "GB of memory at most" in progress


def test_progress_is_written_out_as_soon_as_it_is_printed(tmp_path, monkeypatch):
    """It reaches the job's log through a pipe, which keeps what is printed
    until it is flushed, and a lost runner flushes nothing."""
    source = write_us_source(tmp_path / "source.h5")
    print_options = []
    monkeypatch.setattr(
        compatibility_parts,
        "print",
        lambda *text, **options: print_options.append(options),
        raising=False,
    )

    load_part(
        part_request(tmp_path, source, 1),
        load_country=lambda country: (reading_loader([]), None),
    )

    assert print_options == [{"flush": True}, {"flush": True}]


@pytest.mark.parametrize(
    ("platform", "peak_bytes"), [("linux", 2_048_000), ("darwin", 2_000)]
)
def test_peak_memory_is_given_in_bytes(monkeypatch, platform, peak_bytes):
    """The system reports kilobytes on Linux, GitHub's runners, and bytes on
    macOS."""
    import resource

    monkeypatch.setattr(
        resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=2_000)
    )
    monkeypatch.setattr(compatibility_parts.sys, "platform", platform)

    assert compatibility_parts._peak_memory_bytes() == peak_bytes


def test_a_loader_that_changes_household_ids_is_refused(tmp_path):
    """Core stores IDs as 32-bit integers, so a larger one would not survive."""
    source = write_us_source(tmp_path / "source.h5")
    loader = reading_loader([], lambda household: household - 1)

    with pytest.raises(CompatibilityProbeError, match="households"):
        load_part(
            part_request(tmp_path, source, 1),
            load_country=lambda country: (loader, None),
        )


# ── Loading every part ────────────────────────────────────────────────────


def in_this_process(loaded):
    """Run each part's command here, with a stand-in loader."""

    def run(command, **options):
        request = json.loads(Path(command[-1]).read_text())
        result = load_part(
            request, load_country=lambda country: (reading_loader(loaded), None)
        )
        Path(request["result_path"]).write_text(json.dumps(result))
        return subprocess.CompletedProcess(command, 0, "", "")

    return run


def test_every_part_is_loaded_in_a_process_of_its_own(tmp_path):
    """So the memory one part used is free again for the next."""
    source = write_us_source(tmp_path / "source.h5")
    commands = []

    def run(command, **options):
        commands.append(command)
        # Its progress goes straight to the log, not into this process.
        assert "stdout" not in options and "capture_output" not in options
        return in_this_process([])(command, **options)

    load_every_part(source, "us", 2024, 3, tmp_path / "parts", run=run)

    assert len(commands) == 3
    for command in commands:
        assert command[1:-1] == [
            "-I",
            "-m",
            "policyengine.provenance.compatibility_parts",
        ]


def test_a_part_that_does_not_load_fails_the_check(tmp_path):
    source = write_us_source(tmp_path / "source.h5")
    error = (
        "Traceback (most recent call last):\n"
        '  File "datasets.py", line 80, in create_datasets\n'
        "    county = County(value)\n"
        "ValueError: unknown county 'ATLANTIS'\n"
    )

    def run(command, **options):
        # Without this the child's error would not reach this process.
        assert options["stderr"] == subprocess.PIPE
        if json.loads(Path(command[-1]).read_text())["part"] == 2:
            return subprocess.CompletedProcess(command, 1, None, error)
        return in_this_process([])(command, **options)

    with pytest.raises(CompatibilityProbeError) as refusal:
        load_every_part(source, "us", 2024, 3, tmp_path / "parts", run=run)

    assert "part 2 of 3" in str(refusal.value)
    for shown in error.splitlines()[-3:]:
        assert shown.strip() in str(refusal.value)


def test_a_part_that_ends_without_a_result_fails_the_check(tmp_path):
    source = write_us_source(tmp_path / "source.h5")

    with pytest.raises(CompatibilityProbeError, match="part 1 of 3.*without a result"):
        load_every_part(
            source,
            "us",
            2024,
            3,
            tmp_path / "parts",
            run=lambda command, **options: subprocess.CompletedProcess(
                command, 0, None, ""
            ),
        )


def test_a_part_stopped_by_the_system_says_memory_may_have_run_out(tmp_path):
    source = write_us_source(tmp_path / "source.h5")

    with pytest.raises(CompatibilityProbeError, match="signal 9.*memory"):
        load_every_part(
            source,
            "us",
            2024,
            3,
            tmp_path / "parts",
            run=lambda command, **options: subprocess.CompletedProcess(
                command, -9, "", ""
            ),
        )


def person_without_a_household(tables):
    tables["person"].loc[0, "person_household_id"] = 999


def tax_unit_without_people(tables):
    tables["tax_unit"].loc[HOUSEHOLDS] = 999


def tax_unit_in_two_households(tables):
    # Households 1 and 9 are in different parts.
    people = tables["person"]
    people.loc[people["person_household_id"] == 9, "person_tax_unit_id"] = 101


def tax_unit_in_two_households_of_one_part(tables):
    # Households 1 and 2 are both in the first part. Without household 2's own
    # tax unit, every row is still written exactly once.
    people = tables["person"]
    people.loc[people["person_household_id"] == 2, "person_tax_unit_id"] = 101
    tax_units = tables["tax_unit"]
    tables["tax_unit"] = tax_units[tax_units["tax_unit_id"] != 102]


@pytest.mark.parametrize(
    ("break_links", "table"),
    [
        (person_without_a_household, "person"),
        (tax_unit_without_people, "tax_unit"),
        (tax_unit_in_two_households, "tax_unit"),
        (tax_unit_in_two_households_of_one_part, "tax_unit"),
    ],
)
def test_a_row_that_is_not_in_exactly_one_part_fails_the_check(
    tmp_path, break_links, table
):
    """Splitting a file leaves such rows out, or loads them twice, so no
    part's own load would show the fault. The check refuses them wherever the
    parts divide the file."""
    tables = us_tables()
    break_links(tables)
    source = write_us_source(tmp_path / "source.h5", tables=tables)

    with pytest.raises(CompatibilityProbeError, match=f"/{table}\\b.*one household"):
        load_every_part(
            source, "us", 2024, 3, tmp_path / "parts", run=in_this_process([])
        )


# ── The whole check of a large file ───────────────────────────────────────


def probe_request(tmp_path, source, sample_size=4):
    return {
        "country": "us",
        "model_package": "policyengine-us",
        "model_version": "2.2.3",
        "core_version": "3.34.10",
        "headline_variables": ["household_net_income"],
        "sample_size": sample_size,
        "artifacts": {"us_local_area": {"path": str(source), "year": 2024}},
        "data_folder": str(tmp_path / "datasets"),
        "result_path": str(tmp_path / "result.json"),
    }


def run_sample(tmp_path, monkeypatch, source, steps):
    monkeypatch.setattr(
        compatibility_probe,
        "installed_version",
        lambda package: {
            "policyengine-us": "2.2.3",
            "policyengine-core": "3.34.10",
            "policyengine": "6.20.5",
        }[package],
    )
    loader_calls = []
    read = reading_loader(loader_calls)

    def create_datasets(datasets, years, data_folder, allow_unmanaged):
        Path(data_folder).mkdir(parents=True, exist_ok=True)
        created = read(datasets, years, data_folder, allow_unmanaged)
        steps.append(("loaded", loader_calls[-1]))
        return created

    def load_country(country):
        steps.append(("country model", country))
        return create_datasets, SimpleNamespace(
            get_variable=lambda name: SimpleNamespace(entity="household")
        )

    def simulate(dataset, model, sample, variables_by_entity):
        household = dataset.data.household
        kept = household[household["household_id"].isin(sample)]
        return SimpleNamespace(
            data=SimpleNamespace(
                household=kept.assign(household_net_income=kept["household_id"])
            )
        )

    return run_probe(
        probe_request(tmp_path, source),
        load_country=load_country,
        model_surface=lambda version, package: ([], [], {}),
        simulate=simulate,
        load_every_part=lambda source, country, year, parts, folder: steps.append(
            ("parts", parts)
        ),
    )


def test_a_large_file_is_loaded_in_parts_and_its_sample_run_from_a_file_of_its_own(
    tmp_path, monkeypatch, three_parts
):
    source = write_us_source(tmp_path / "source.h5")
    sample = sample_household_ids(range(1, HOUSEHOLDS + 1), 4)
    steps = []

    result = run_sample(tmp_path, monkeypatch, source, steps)

    assert steps == [
        # Before the country model, so this process is small while they load.
        ("parts", 3),
        ("country model", "us"),
        ("loaded", sample),
    ]
    assert result["artifacts"]["us_local_area"] == {
        "households": HOUSEHOLDS,
        "sample_households": 4,
        "sample_household_ids_sha256": household_ids_sha256(sample),
        "totals": {"household_net_income": sum(number**2 * 10.0 for number in sample)},
    }


def test_a_large_file_gives_the_same_result_as_the_file_loaded_whole(
    tmp_path, monkeypatch
):
    source = write_us_source(tmp_path / "source.h5")
    whole_steps, split_steps = [], []

    whole = run_sample(tmp_path / "whole", monkeypatch, source, whole_steps)
    monkeypatch.setattr(compatibility_parts, "part_count", lambda source, country: 3)
    split = run_sample(tmp_path / "split", monkeypatch, source, split_steps)

    assert split == whole
    # A file within the limit is loaded whole, as before.
    assert whole_steps == [
        ("country model", "us"),
        ("loaded", list(range(1, HOUSEHOLDS + 1))),
    ]
