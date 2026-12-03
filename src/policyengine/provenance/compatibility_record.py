"""Records of a compatibility check of one data build against one model version.

``scripts/bundle.py check-compatibility`` writes a record when one build
passes: its H5 files store no column its build model defined that the new
model does not, and a 2,000-household sample runs under the new model with
positive totals for the headline variables. ``certify-data`` certifies that
exact build, model wheel and core on the basis
``compatibility_checked_exact_pair`` and stores the record in
``data/compatibility/<country>.json``; a model loads such a certificate only
when that file holds a matching record.

A record names the build by the SHA-256 of its raw ``release_manifest.json``
and the model by the SHA-256 of its PyPI wheel. This module imports nothing
from the rest of ``policyengine.provenance``, so certification and the
runtime check can both import it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from importlib.resources import files
from pathlib import Path
from typing import Callable, Final, Literal, Optional

from pydantic import BaseModel, Field

BASIS_COMPATIBILITY_CHECKED: Final = "compatibility_checked_exact_pair"
COMPATIBILITY_RECORDS_SCHEMA_VERSION: Final = 1
SHA256_PATTERN = r"^[0-9a-f]{64}$"


class CompatibilityModelPackage(BaseModel):
    """The exact model wheel the check installed."""

    model_config = {"extra": "forbid"}

    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    wheel_sha256: str = Field(pattern=SHA256_PATTERN)
    wheel_url: str = Field(min_length=1)


class CompatibilitySample(BaseModel):
    """How the check drew its households.

    ``sha256_rank_v1``: each household ID is written as a decimal integer,
    ranked by the SHA-256 hex digest of ``f"{salt}:{id}"``, and the ``size``
    lowest-ranked households are kept (all of them when a file has fewer).
    """

    model_config = {"extra": "forbid"}

    method: Literal["sha256_rank_v1"]
    salt: str = Field(min_length=1)
    size: int = Field(gt=0)


class CompatibilityArtifactCheck(BaseModel):
    """One H5 file of the build, as the check read and ran it."""

    model_config = {"extra": "forbid"}

    path: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    sha256: str = Field(pattern=SHA256_PATTERN)
    year: int
    households: int = Field(gt=0)
    sample_households: int = Field(gt=0)
    sample_household_ids_sha256: str = Field(pattern=SHA256_PATTERN)
    """SHA-256 of the sampled household IDs, sorted, one decimal per line."""
    totals: dict[str, float] = Field(min_length=1)
    """Weighted totals of the headline variables over the sample, using the
    file's own weights (not scaled up to the whole file)."""


class CompatibilityRecord(BaseModel):
    """A passed check of one build against one model wheel and core."""

    model_config = {"extra": "forbid"}

    schema_version: Literal[1] = 1
    compatibility_basis: Literal["compatibility_checked_exact_pair"] = (
        BASIS_COMPATIBILITY_CHECKED
    )
    country: Literal["uk", "us"]
    manifest_uri: str = Field(min_length=1)
    manifest_sha256: str = Field(pattern=SHA256_PATTERN)
    """SHA-256 of the raw ``release_manifest.json`` bytes."""
    release: Optional[str] = None
    build: str = Field(min_length=1)
    built_with_model_version: str = Field(min_length=1)
    built_with_core_version: str = Field(min_length=1)
    model_package: CompatibilityModelPackage
    core_version: str = Field(min_length=1)
    policyengine_version: str = Field(min_length=1)
    """The .py version that ran the sample."""
    sample: CompatibilitySample
    headline_variables: list[str] = Field(min_length=1)
    artifacts: dict[str, CompatibilityArtifactCheck] = Field(min_length=1)
    never_modelled_columns: list[str]
    """Stored columns neither model defines; no model reads them."""
    defaulted_inputs: list[str]
    """Inputs of the new model the files do not store and the build model
    did not have; runs on the build use their defaults."""
    checked_at: str = Field(min_length=1)


class CompatibilityRecords(BaseModel):
    """The records one country's certificates rest on."""

    model_config = {"extra": "forbid"}

    schema_version: Literal[1] = COMPATIBILITY_RECORDS_SCHEMA_VERSION
    country: Literal["uk", "us"]
    records: list[CompatibilityRecord] = Field(default_factory=list)


#: The value of each field a record can be matched on.
RECORD_BINDINGS: dict[str, Callable[[CompatibilityRecord], str]] = {
    "country": lambda record: record.country,
    "manifest_sha256": lambda record: record.manifest_sha256,
    "build": lambda record: record.build,
    "model_package": lambda record: record.model_package.name,
    "model_version": lambda record: record.model_package.version,
    "wheel_sha256": lambda record: record.model_package.wheel_sha256,
    "core_version": lambda record: record.core_version,
}


def compatibility_records_path(data_dir: Path, country: str) -> Path:
    """Return the records file for ``country`` under a package data folder."""
    return Path(data_dir) / "compatibility" / f"{country}.json"


def read_compatibility_records(path: Path, country: str) -> list[CompatibilityRecord]:
    """Read a country's records file; a missing file holds no records."""
    path = Path(path)
    if not path.exists():
        return []
    stored = CompatibilityRecords.model_validate_json(path.read_bytes())
    if stored.country != country:
        raise ValueError(f"{path} holds {stored.country} records, not {country}.")
    for record in stored.records:
        if record.country != country:
            raise ValueError(
                f"{path} holds a {record.country} record among {country} records."
            )
    return list(stored.records)


def write_compatibility_records(
    path: Path, country: str, records: Iterable[CompatibilityRecord]
) -> None:
    """Replace a country's records file; with no records, remove it."""
    path = Path(path)
    records = list(records)
    if not records:
        path.unlink(missing_ok=True)
        return
    stored = CompatibilityRecords.model_validate(
        {"country": country, "records": records}
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(stored.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    )


def bundled_compatibility_records(country: str) -> list[CompatibilityRecord]:
    """Read the records installed with this package for ``country``."""
    resource = files("policyengine").joinpath(
        "data", "compatibility", f"{country}.json"
    )
    if not resource.is_file():
        return []
    stored = CompatibilityRecords.model_validate_json(resource.read_bytes())
    if stored.country != country or any(
        record.country != country for record in stored.records
    ):
        raise ValueError(
            f"The installed compatibility records for {country} name another country."
        )
    return list(stored.records)


def compatibility_record_problems(
    record: CompatibilityRecord, **expected: Optional[str]
) -> list[str]:
    """Describe each named field on which ``record`` differs from ``expected``.

    Fields are those of ``RECORD_BINDINGS``. An expected value of ``None``
    is a problem too: there is nothing to compare the record with.
    """
    problems = []
    for field, value in expected.items():
        try:
            recorded = RECORD_BINDINGS[field](record)
        except KeyError as exc:
            raise TypeError(f"Records are not matched on {field!r}.") from exc
        if value is None:
            problems.append(f"{field}: nothing to compare the record's {recorded} with")
        elif recorded != value:
            problems.append(f"{field}: the record names {recorded}, not {value}")
    return problems


def matching_compatibility_record(
    records: Iterable[CompatibilityRecord], **expected: Optional[str]
) -> Optional[CompatibilityRecord]:
    """Return the first record that matches every expected field, if any."""
    for record in records:
        if not compatibility_record_problems(record, **expected):
            return record
    return None
