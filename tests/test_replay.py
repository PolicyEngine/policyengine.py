"""A second analyst can check a run with only synthetic, local evidence."""

import json
from dataclasses import replace

import pytest
from microdf import MicroSeries
from pydantic import ValidationError

from policyengine.provenance.replay import (
    ReplayComparison,
    ReplayRecord,
    compare_replay,
)
from policyengine.provenance.trace import (
    build_simulation_trace_tro,
    canonical_json_bytes,
    compute_trace_composition_fingerprint,
)
from policyengine.provenance.verify import ArtifactCheck, verify_trace_tro_path

PEOPLE = [{"id": "p1", "earnings": 10}, {"id": "p2", "earnings": 30}]
INPUT = {"people": PEOPLE, "weights": [1, 3]}


def _run(directory, inputs, *, dependency="a", skip=()):
    """Write a fresh TRACE run. The two observations also form a weighted example."""
    directory.mkdir()
    earnings = [person["earnings"] for person in inputs["people"]]
    results = {
        "household_total": sum(earnings),
        "weighted_mean": float(MicroSeries(earnings, weights=inputs["weights"]).mean()),
    }
    bundle = {
        "@graph": [
            {
                "@type": "trov:TransparentResearchObject",
                "trov:hasComposition": {
                    "trov:hasFingerprint": {
                        "trov:sha256": compute_trace_composition_fingerprint([])
                    }
                },
            }
        ]
    }
    runtime = {"synthetic_dependency_sha256": dependency * 64}
    tro = build_simulation_trace_tro(
        bundle_tro=bundle,
        bundle_tro_location="bundle.json",
        input_payload=inputs,
        results_payload=results,
        runtime_payload=runtime,
        simulation_id=directory.name,
    )
    for name, value in {
        "bundle": bundle,
        "input": inputs,
        "results": results,
        "runtime": runtime,
        "run": tro,
    }.items():
        (directory / f"{name}.json").write_bytes(canonical_json_bytes(value))
    return verify_trace_tro_path(directory / "run.json", skip=skip)


def _capture(report, ids=("p1", "p2"), **overrides):
    fields = {"entity": "person", "period": "2026", "row_count": 2}
    return ReplayRecord.capture(report, ids=ids, **(fields | overrides))


def test_second_analyst_recovers_household_and_weighted_pair(tmp_path):
    first = tmp_path / "first"
    report = _run(first, INPUT)
    before = {p.name: p.read_bytes() for p in first.iterdir()}
    sidecar = tmp_path / "expected.json"
    sidecar.write_text(_capture(report).model_dump_json())
    saved = sidecar.read_text()
    assert "p1" not in saved and str(tmp_path) not in saved
    assert all("location" not in item for item in json.loads(saved)["artifacts"])
    expected = ReplayRecord.model_validate_json(sidecar.read_bytes())

    inputs = json.loads((first / "input.json").read_bytes())
    assert inputs["people"] == PEOPLE
    ids = [p["id"] for p in inputs["people"]]
    rerun = _run(tmp_path / "second", inputs)
    assert json.loads((tmp_path / "second/results.json").read_bytes()) == {
        "household_total": 40,
        "weighted_mean": 25,
    }
    comparison = compare_replay(
        expected, _capture(rerun, ids), required_artifacts={"runtime"}
    )
    assert comparison.matched
    assert (
        ReplayComparison.model_validate_json(comparison.model_dump_json()) == comparison
    )

    # Only p2's earnings change. Four extra units on a row with 3/4 of the weight.
    inputs["people"][1]["earnings"] += 4
    changed = _run(tmp_path / "changed", inputs)
    delta = compare_replay(expected, _capture(changed, ids))
    assert delta.mismatches == ("artifact:input", "artifact:results")
    assert not delta.matched and not delta.incomplete
    assert json.loads((tmp_path / "changed/results.json").read_bytes()) == {
        "household_total": 44,
        "weighted_mean": 28,
    }

    original = json.loads((first / "input.json").read_bytes())
    other = _run(tmp_path / "dependency", original, dependency="b")
    assert other.ok
    assert compare_replay(expected, _capture(other)).mismatches == ("artifact:runtime",)
    assert verify_trace_tro_path(first / "run.json").ok
    assert {p.name: p.read_bytes() for p in first.iterdir()} == before


@pytest.fixture
def report(tmp_path):
    return _run(tmp_path / "run", INPUT)


def test_saved_record_version_round_trip(report):
    record = _capture(report)
    saved = record.model_dump_json()
    assert json.loads(saved)["version"] == 1
    assert ReplayRecord.model_validate_json(saved) == record


def test_reject_missing_record_version(report):
    saved = _capture(report).model_dump_json(exclude={"version"})
    with pytest.raises(ValidationError, match="version"):
        ReplayRecord.model_validate_json(saved)


@pytest.mark.parametrize("version", [2, True, 1.0, "1"])
def test_reject_unsupported_record_version(report, version):
    saved = _capture(report).model_dump(mode="json") | {"version": version}
    with pytest.raises(ValidationError, match="version"):
        ReplayRecord.model_validate_json(json.dumps(saved))


@pytest.mark.parametrize(
    "change",
    [
        {"ids": ["p2", "p1"]},
        {"entity": "household"},
        {"period": "2027"},
    ],
)
def test_order_binds_ids_entity_and_period_at_constant_row_count(report, change):
    expected = _capture(report)
    actual = _capture(report, **change)
    assert actual.ordered_ids_sha256 != expected.ordered_ids_sha256
    result = compare_replay(expected, actual)
    assert result.mismatches == ("ordered_ids",)
    assert not result.matched and not result.incomplete


def test_truncated_ids_disagree_with_weight_count(report):
    ids = [person["id"] for person in INPUT["people"]]
    truncated = _capture(report, ids[:-1], row_count=len(INPUT["weights"]))
    assert truncated.ordered_ids_sha256 is None
    result = compare_replay(_capture(report), truncated)
    assert result.incomplete == ("actual:ordered_ids",)
    assert result.mismatches == ()
    assert not result.matched


@pytest.mark.parametrize(
    "ids",
    [
        None,
        [],
        ["p1"],
        ["p1", None],
        ["p1", " "],
        ["p1", "p1"],
        [2, True],
        "ab",
        {"p1", "p2"},
    ],
)
def test_missing_or_ambiguous_ids_never_match(report, ids):
    record = _capture(report, ids)
    result = compare_replay(record, record)
    assert result.incomplete == ("actual:ordered_ids", "expected:ordered_ids")
    assert not result.matched


def test_integer_ids_remain_distinct_from_text(report):
    result = compare_replay(_capture(report, [1, 2]), _capture(report, ["1", "2"]))
    assert result.mismatches == ("ordered_ids",)


def test_skips_do_not_hide_verified_differences(tmp_path, report):
    skipped = _run(tmp_path / "second", {**INPUT, "weights": [2, 2]}, skip={"runtime"})
    assert skipped.ok  # Existing verification deliberately permits skips.
    result = compare_replay(_capture(report), _capture(skipped))
    assert not result.matched
    assert result.mismatches == ("artifact:input", "artifact:results")
    assert result.incomplete == ("actual:artifact:runtime",)


def test_a_skipped_dependency_alone_prevents_a_match(tmp_path, report):
    skipped = _run(tmp_path / "second", INPUT, skip={"runtime"})
    result = compare_replay(_capture(report), _capture(skipped))
    assert not result.matched and not result.mismatches
    assert result.incomplete == ("actual:artifact:runtime",)
    reverse = compare_replay(_capture(skipped), _capture(report))
    assert reverse.incomplete == ("expected:artifact:runtime",)


def test_missing_requirement_even_when_both_runs_omit_it(report):
    record = _capture(report)
    result = compare_replay(record, record, required_artifacts={"reform"})
    assert result.incomplete == ("actual:artifact:reform", "expected:artifact:reform")
    assert not result.matched
    empty = _capture(replace(report, artifacts=[]))
    result = compare_replay(empty, empty)
    assert result.incomplete == (
        "actual:artifact:bundle_tro",
        "actual:artifact:input",
        "actual:artifact:results",
        "expected:artifact:bundle_tro",
        "expected:artifact:input",
        "expected:artifact:results",
    )
    assert not result.matched


@pytest.mark.parametrize("extra_side", ["actual", "expected"])
def test_one_sided_optional_artifact_is_a_mismatch(report, extra_side):
    baseline = _capture(report)
    extra = ArtifactCheck("extra", "a" * 64, None, "ok")
    extended = _capture(replace(report, artifacts=[*report.artifacts, extra]))
    if extra_side == "actual":
        result = compare_replay(baseline, extended)
    else:
        result = compare_replay(extended, baseline)
    assert result.mismatches == ("artifact:extra",)
    assert result.incomplete == ()
    assert not result.matched


@pytest.mark.parametrize(
    "name, required", [("results", set()), ("runtime", {"runtime"})]
)
def test_one_sided_required_artifact_is_incomplete(report, name, required):
    full = _capture(report)
    checks = [check for check in report.artifacts if check.artifact_id != name]
    missing = _capture(replace(report, artifacts=checks))
    result = compare_replay(full, missing, required_artifacts=required)
    assert result.incomplete == (f"actual:artifact:{name}",)
    assert result.mismatches == ()
    assert not result.matched
    reverse = compare_replay(missing, full, required_artifacts=required)
    assert reverse.incomplete == (f"expected:artifact:{name}",)
    assert reverse.mismatches == ()
    assert not reverse.matched


def test_duplicate_artifact_is_incomplete(report):
    full = _capture(report)
    checks = [*report.artifacts, report.artifacts[0]]
    duplicate = _capture(replace(report, artifacts=checks))
    result = compare_replay(full, duplicate)
    assert result.incomplete == ("actual:artifact:bundle_tro",)
    assert not result.matched
    reverse = compare_replay(duplicate, full)
    assert reverse.incomplete == ("expected:artifact:bundle_tro",)
    assert not reverse.matched


def test_missing_and_tampered_files_are_distinct(tmp_path, report):
    expected = _capture(report)
    directory = tmp_path / "run"
    (directory / "runtime.json").unlink()
    (directory / "results.json").write_bytes(b"{}")
    actual = _capture(verify_trace_tro_path(directory / "run.json"))
    result = compare_replay(expected, actual)
    assert result.mismatches == ("actual:artifact:results",)
    assert compare_replay(actual, expected).mismatches == ("expected:artifact:results",)
    assert result.incomplete == ("actual:artifact:runtime",)
    assert not result.matched


def test_bad_fingerprint_cannot_pass(report):
    bad = _capture(replace(report, fingerprint_status="mismatch"))
    assert compare_replay(bad, _capture(report)).mismatches == ("expected:fingerprint",)
    unknown = _capture(replace(report, fingerprint_status="unknown"))
    assert compare_replay(unknown, _capture(report)).incomplete == (
        "expected:fingerprint",
    )


def test_required_artifacts_cannot_be_a_bare_string(report):
    record = _capture(report)
    with pytest.raises(TypeError, match="required_artifacts"):
        compare_replay(record, record, required_artifacts="runtime")


@pytest.mark.parametrize(
    "changes", [{"entity": " "}, {"period": ""}, {"row_count": 0, "ids": []}]
)
def test_incomplete_table_context(report, changes):
    result = compare_replay(_capture(report, **changes), _capture(report))
    assert result.incomplete == ("expected:ordered_ids",)


@pytest.mark.parametrize(
    "change",
    [
        {"ordered_ids_sha256": "bad"},
        {"ordered_ids_sha256": "A" * 64},
        {"unexpected": 1},
        {"row_count": "2"},
        {"row_count": True},
        {"row_count": 2.0},
    ],
)
def test_reject_malformed_saved_record(report, change):
    saved = _capture(report).model_dump(mode="json") | change
    with pytest.raises(ValidationError):
        ReplayRecord.model_validate_json(json.dumps(saved))


def test_reject_saved_artifact_location(report):
    saved = _capture(report).model_dump(mode="json")
    saved["artifacts"][0]["location"] = "bundle.json"
    with pytest.raises(ValidationError, match="location"):
        ReplayRecord.model_validate_json(json.dumps(saved))


def test_reject_missing_ordered_ids_digest_key(report):
    saved = _capture(report).model_dump_json(exclude={"ordered_ids_sha256"})
    with pytest.raises(ValidationError, match="ordered_ids_sha256"):
        ReplayRecord.model_validate_json(saved)


def test_reject_non_json_bytes():
    with pytest.raises(ValidationError):
        ReplayRecord.model_validate_json(b"not JSON")


@pytest.mark.parametrize("change", [{"status": "OK"}, {"expected_sha256": "A" * 64}])
def test_invalid_saved_artifact_is_incomplete(report, change):
    expected = _capture(report)
    saved = expected.model_dump(mode="json")
    saved["artifacts"][0].update(change)
    actual = ReplayRecord.model_validate_json(json.dumps(saved))
    result = compare_replay(expected, actual)
    assert result.incomplete == ("actual:artifact:bundle_tro",)
    assert result.mismatches == ()
    assert not result.matched


@pytest.mark.parametrize("digest", [None, "", "bad"])
def test_missing_digest_cannot_pass_even_with_ok_status(report, digest):
    check = replace(report.artifacts[0], expected_sha256=digest)
    record = _capture(replace(report, artifacts=[check, *report.artifacts[1:]]))
    assert compare_replay(record, record).incomplete == (
        "actual:artifact:bundle_tro",
        "expected:artifact:bundle_tro",
    )


def test_artifact_order_is_irrelevant_but_names_are_bound(report):
    expected = _capture(report)
    checks = list(reversed(report.artifacts))
    assert compare_replay(expected, _capture(replace(report, artifacts=checks))).matched
    a, b = checks[:2]
    checks[:2] = [
        replace(a, artifact_id=b.artifact_id),
        replace(b, artifact_id=a.artifact_id),
    ]
    result = compare_replay(expected, _capture(replace(report, artifacts=checks)))
    assert set(result.mismatches) == {
        f"artifact:{a.artifact_id}",
        f"artifact:{b.artifact_id}",
    }
