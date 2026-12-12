"""Opt-in comparison of two TRACE run reports and caller-supplied row order.

Save the first ReplayRecord independently as JSON. Capture the second from a
fresh verification report and the IDs observed in that run. A match covers
only this evidence. It cannot establish that a computation ran or certify
a release. The record omits raw row IDs and paths. Protect the digest like
the source data because someone could use it to check a guessed ID list.

For example, given a saved record and a new verify_trace_tro_path report::

    expected = ReplayRecord.model_validate_json(saved_json)
    actual = ReplayRecord.capture(
        report, entity="person", period="2026", row_count=len(table),
        ids=table["person_id"].tolist(),
    )
    comparison = compare_replay(expected, actual, required_artifacts={"runtime"})
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence, Set
from typing import Self

from pydantic import BaseModel, Field

from .receipt import SHA256_PATTERN
from .trace import canonical_json_bytes
from .verify import TROVerificationReport


def _order_digest(
    entity: str, period: str, row_count: int, ids: Sequence[str | int | None] | None
) -> str | None:
    if not isinstance(ids, Sequence) or isinstance(ids, str | bytes | bytearray):
        return None
    ordered = list(ids)
    if not ordered or len(ordered) != row_count:
        return None
    # Keep integer and text IDs distinct. A bool must not stand in for an int.
    if any(
        type(i) is not int and not (isinstance(i, str) and i.strip()) for i in ordered
    ):
        return None
    if len(set(ordered)) != row_count:
        return None
    payload = {"entity": entity, "period": period, "ids": ordered}
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


class _Artifact(BaseModel, frozen=True, strict=True, extra="forbid"):
    artifact_id: str
    expected_sha256: str | None
    status: str


class ReplayRecord(BaseModel, frozen=True, strict=True, extra="forbid"):
    """Evidence for a single entity table in one period of a run."""

    entity: str
    period: str
    row_count: int
    ordered_ids_sha256: str | None = Field(pattern=SHA256_PATTERN)
    fingerprint_status: str
    artifacts: tuple[_Artifact, ...]

    @classmethod
    def capture(
        cls,
        report: TROVerificationReport,
        *,
        entity: str,
        period: str,
        row_count: int,
        ids: Sequence[str | int | None] | None,
    ) -> Self:
        """Use the table's independent row count and IDs in observed order.

        Pass a text period and native Python integers or strings for IDs.
        For a pandas Series or NumPy array, use its tolist() method.
        """
        return cls(
            entity=entity,
            period=period,
            row_count=row_count,
            ordered_ids_sha256=_order_digest(entity, period, row_count, ids),
            fingerprint_status=report.fingerprint_status,
            artifacts=tuple(
                _Artifact.model_validate(check, from_attributes=True)
                for check in report.artifacts
            ),
        )

    @property
    def _order(self) -> tuple[str, str, int, str] | None:
        if (
            not self.entity.strip()
            or not self.period.strip()
            or self.row_count <= 0
            or not self.ordered_ids_sha256
        ):
            return None
        return self.entity, self.period, self.row_count, self.ordered_ids_sha256


class ReplayComparison(BaseModel, frozen=True, strict=True, extra="forbid"):
    """A comparison can have both known differences and gaps in evidence.

    A prefix of expected: or actual: identifies a problem within that run.
    Unprefixed mismatches describe differences between the two runs.
    """

    mismatches: tuple[str, ...]
    incomplete: tuple[str, ...]

    @property
    def matched(self) -> bool:
        return not self.mismatches and not self.incomplete


def compare_replay(
    expected: ReplayRecord,
    actual: ReplayRecord,
    *,
    required_artifacts: Set[str] = frozenset(),
) -> ReplayComparison:
    """Compare by artifact ID, irrespective of the order of checks.

    Both reports must cover input, results, bundle_tro and every artifact
    declared by either report. Specify additional requirements independently
    (e.g. {"runtime"}) to detect omissions common to both runs.
    """
    if isinstance(required_artifacts, str | bytes):
        raise TypeError("Pass required_artifacts as a set of names")
    mismatches = set()
    incomplete = set()
    required = {"input", "results", "bundle_tro"} | set(required_artifacts)
    for record in (expected, actual):
        required.update(check.artifact_id for check in record.artifacts)

    def verified(side: str, record: ReplayRecord) -> dict[str, str]:
        if record.fingerprint_status == "mismatch":
            mismatches.add(f"{side}:fingerprint")
        elif record.fingerprint_status != "ok":
            incomplete.add(f"{side}:fingerprint")
        if record._order is None:
            incomplete.add(f"{side}:ordered_ids")

        hashes: dict[str, str] = {}
        seen: set[str] = set()
        for check in record.artifacts:
            name = check.artifact_id
            if name in seen or not name.strip():
                incomplete.add(f"{side}:artifact:{name}")
                hashes.pop(name, None)
                continue
            seen.add(name)
            if check.status == "mismatch":
                mismatches.add(f"{side}:artifact:{name}")
            elif (
                check.status != "ok"
                or not check.expected_sha256
                or not re.fullmatch(SHA256_PATTERN, check.expected_sha256)
            ):
                incomplete.add(f"{side}:artifact:{name}")
            else:
                hashes[name] = check.expected_sha256
        for name in required - seen:
            incomplete.add(f"{side}:artifact:{name}")
        return hashes

    left = verified("expected", expected)
    right = verified("actual", actual)
    for name in left.keys() & right.keys():
        if left[name] != right[name]:
            mismatches.add(f"artifact:{name}")
    first_order, second_order = expected._order, actual._order
    if first_order and second_order and first_order != second_order:
        mismatches.add("ordered_ids")

    return ReplayComparison(
        mismatches=tuple(sorted(mismatches)), incomplete=tuple(sorted(incomplete))
    )
