"""The local manifest is an opt-in transport for the bundle's exact bytes.

The unset cases characterize certification on main (485dc2330), including
fetched, bundled-offline, and refused pairs. No credentials or network are used.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from policyengine.provenance import manifest as manifests
from policyengine.provenance.compatibility_record import CompatibilityRecord

ENVIRONMENT_VARIABLE = "POLICYENGINE_UK_DATA_MANIFEST_FILE"
MODEL = "2.130.1"
OTHER_MODEL = "2.130.2"
CORE = "3.33.0"
BUILD = "test-data-build"
FINGERPRINT = "sha256:test-build"
WHEEL_SHA256 = "c" * 64
_DEFAULT = object()


def _payload():
    return {
        "schema_version": 1,
        "data_package": {"name": "policyengine-uk-data", "version": "test-release"},
        "build": {
            "build_id": BUILD,
            "built_with_core_package": {"name": "policyengine-core", "version": CORE},
            "built_with_model_package": {
                "name": "policyengine-uk",
                "version": MODEL,
                "git_sha": "abc123",
                "data_build_fingerprint": FINGERPRINT,
            },
        },
        "default_datasets": {"national": "test_dataset"},
        "artifacts": {
            "test_dataset": {
                "kind": "microdata",
                "path": "test_dataset.h5",
                "repo_id": "policyengine/test-data",
                "revision": "test-release",
                "sha256": "d" * 64,
            }
        },
    }


def _manifest_bytes(payload):
    # Whitespace and the final newline are deliberately part of the pin.
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def _bundled_certification():
    """The certificate a bundle carries when its model is the build's model."""
    return {
        "compatibility_basis": "built_with_model_package",
        "certified_for_model_version": MODEL,
        "certified_for_core_version": CORE,
        "data_build_id": BUILD,
        "built_with_model_version": MODEL,
        "built_with_model_git_sha": "abc123",
        "data_build_fingerprint": FINGERPRINT,
        "certified_by": "test-bundle",
    }


def _checked_certification():
    """A certificate of one build, model and core on a compatibility check."""
    return {
        **_bundled_certification(),
        "compatibility_basis": "compatibility_checked_exact_pair",
        "core_binding": "certified",
    }


def _install_compatibility_record(monkeypatch, raw_bytes):
    """Install the record of a check of the build whose manifest is ``raw_bytes``."""
    record = CompatibilityRecord.model_validate(
        {
            "country": "uk",
            "manifest_uri": "hf://policyengine/test-data/release_manifest.json",
            "manifest_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "build": BUILD,
            "built_with_model_version": MODEL,
            "built_with_core_version": CORE,
            "model_package": {
                "name": "policyengine-uk",
                "version": MODEL,
                "wheel_sha256": WHEEL_SHA256,
                "wheel_url": "https://example.invalid/policyengine_uk.whl",
            },
            "core_version": CORE,
            "policyengine_version": "6.10.1",
            "sample": {"method": "sha256_rank_v1", "salt": "test", "size": 10},
            "headline_variables": ["household_net_income"],
            "artifacts": {
                "test_dataset": {
                    "path": "test_dataset.h5",
                    "revision": "f" * 40,
                    "sha256": "d" * 64,
                    "year": 2024,
                    "households": 10,
                    "sample_households": 10,
                    "sample_household_ids_sha256": "9" * 64,
                    "totals": {"household_net_income": 1.0},
                }
            },
            "never_modelled_columns": [],
            "defaulted_inputs": [],
            "checked_at": "2026-12-04T00:00:00Z",
        }
    )
    monkeypatch.setattr(
        manifests, "bundled_compatibility_records", lambda country: [record]
    )


def _install_bundle(tmp_path, monkeypatch, payload=None, certification=_DEFAULT):
    """Install synthetic package resources, exercising the real TRO pin reader."""
    manifests.get_data_release_manifest.cache_clear()
    manifests.get_release_manifest.cache_clear()
    payload = payload if payload is not None else _payload()
    raw_bytes = _manifest_bytes(payload)
    local_path = tmp_path / "release_manifest.json"
    local_path.write_bytes(raw_bytes)
    resource_root = tmp_path / "package"
    bundle_dir = resource_root / "data" / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    country = {
        "schema_version": 1,
        "country_id": "uk",
        "policyengine_version": "6.10.1",
        "model_package": {
            "name": "policyengine-uk",
            "version": MODEL,
            "sha256": WHEEL_SHA256,
        },
        "data_package": {
            "name": "policyengine-uk-data",
            "version": "test-release",
            "repo_id": "policyengine/test-data",
            "release_manifest_revision": "f" * 40,
        },
        "default_dataset": "test_dataset",
        "certified_data_artifact": {
            "dataset": "test_dataset",
            "uri": f"hf://policyengine/test-data/test_dataset.h5@{'f' * 40}",
            "sha256": "d" * 64,
        },
        "datasets": {
            "test_dataset": {
                "path": "test_dataset.h5",
                "revision": "f" * 40,
                "sha256": "d" * 64,
            }
        },
        "certification": (
            _bundled_certification() if certification is _DEFAULT else certification
        ),
    }
    (bundle_dir / "manifest.json").write_text(
        json.dumps({"data_releases": {"uk": country}})
    )
    tro = {
        "@graph": [
            {
                "@id": "tro",
                "trov:hasArrangement": [
                    {
                        "trov:hasArtifactLocation": [
                            {
                                "trov:hasArtifact": {
                                    "@id": "composition/1/artifact/data_release_manifest"
                                },
                                "trov:hasLocation": (
                                    "https://huggingface.co/policyengine/test-data/resolve/"
                                    f"{'f' * 40}/release_manifest.json"
                                ),
                            }
                        ]
                    }
                ],
                "trov:hasComposition": {
                    "@id": "composition/1",
                    "trov:hasArtifact": [
                        {
                            "@id": "composition/1/artifact/data_release_manifest",
                            "trov:sha256": hashlib.sha256(raw_bytes).hexdigest(),
                        }
                    ],
                },
            }
        ]
    }
    trace_path = bundle_dir / "uk.trace.tro.jsonld"
    trace_path.write_text(json.dumps(tro))
    monkeypatch.setattr(manifests, "files", lambda package: resource_root)
    return local_path, trace_path, raw_bytes


@pytest.fixture(autouse=True)
def _isolated_manifest_settings(monkeypatch):
    monkeypatch.delenv(ENVIRONMENT_VARIABLE, raising=False)
    monkeypatch.delenv("POLICYENGINE_US_DATA_MANIFEST_FILE", raising=False)
    manifests.get_data_release_manifest.cache_clear()
    manifests.get_release_manifest.cache_clear()
    yield
    manifests.get_data_release_manifest.cache_clear()
    manifests.get_release_manifest.cache_clear()


def _certify(**kwargs):
    implementation = kwargs.pop(
        "_implementation", manifests.certify_data_release_compatibility
    )
    return implementation(
        "uk",
        runtime_model_version=kwargs.pop("runtime_model_version", MODEL),
        runtime_core_version=kwargs.pop("runtime_core_version", CORE),
        **kwargs,
    )


def test_matching_local_manifest_certifies_without_a_network_call(
    tmp_path, monkeypatch
):
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with patch.object(
        manifests.requests, "get", side_effect=requests.ConnectionError("HF is down")
    ) as network:
        certification = _certify()
        loaded = manifests.get_data_release_manifest("uk")

    network.assert_not_called()
    assert (
        certification.compatibility_basis == "exact_build_model_version_local_manifest"
    )
    assert certification.certified_for_model_version == MODEL
    assert certification.data_build_id == BUILD
    assert certification.data_build_fingerprint == FINGERPRINT
    assert loaded.source_sha256 == hashlib.sha256(raw_bytes).hexdigest()
    assert loaded.artifacts["test_dataset"].revision == "f" * 40
    # Source information stays out of public manifest JSON round trips.
    expected = manifests.DataReleaseManifest.model_validate_json(raw_bytes)
    expected.artifacts["test_dataset"].revision = "f" * 40
    assert loaded.model_dump(mode="json") == expected.model_dump(mode="json")


@settings(
    max_examples=80,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    position=st.integers(min_value=0, max_value=len(_manifest_bytes(_payload())) - 1)
)
def test_any_one_byte_mutation_is_refused(tmp_path, monkeypatch, position):
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    altered = bytearray(raw_bytes)
    altered[position] ^= 1
    local_path.write_bytes(altered)
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with patch.object(manifests.requests, "get") as network:
        with pytest.raises(ValueError) as error:
            _certify()

    network.assert_not_called()
    assert hashlib.sha256(raw_bytes).hexdigest() in str(error.value)
    assert hashlib.sha256(altered).hexdigest() in str(error.value)


def test_another_release_is_refused_even_with_an_environment_digest(
    tmp_path, monkeypatch
):
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    another_release = _payload()
    another_release["build"]["build_id"] = "another-release"
    altered_bytes = _manifest_bytes(another_release)
    local_path.write_bytes(altered_bytes)
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    monkeypatch.setenv(
        "POLICYENGINE_UK_DATA_MANIFEST_SHA256",
        hashlib.sha256(altered_bytes).hexdigest(),
    )

    with pytest.raises(ValueError) as error:
        _certify()

    assert hashlib.sha256(raw_bytes).hexdigest() in str(error.value)
    assert hashlib.sha256(altered_bytes).hexdigest() in str(error.value)


@pytest.mark.parametrize("failure", ["missing", "unreadable", "directory", "empty"])
def test_bad_local_path_is_a_hard_error(tmp_path, monkeypatch, failure):
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    setting = str(local_path)
    if failure == "missing":
        local_path.unlink()
    elif failure == "unreadable":
        read_bytes = Path.read_bytes

        def read_unless_local(path):
            if path == local_path:
                raise PermissionError("test permission denied")
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", read_unless_local)
    elif failure == "directory":
        setting = str(tmp_path)
    else:
        setting = ""
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, setting)

    with patch.object(manifests.requests, "get") as network:
        with pytest.raises(ValueError) as error:
            _certify()

    network.assert_not_called()
    assert ENVIRONMENT_VARIABLE in str(error.value)
    assert hashlib.sha256(raw_bytes).hexdigest() in str(error.value)
    assert "actual" in str(error.value).lower()


@pytest.mark.parametrize(
    "failure",
    [
        "absent-trace",
        "absent-pin",
        "invalid-pin",
        "other-artifact",
        "absent-location",
        "stale-release-location",
        "duplicate-pin",
        "duplicate-location",
        "malformed-graph",
        "malformed-composition",
    ],
)
def test_local_manifest_requires_the_bundled_manifest_artifact_pin(
    tmp_path, monkeypatch, failure
):
    local_path, trace_path, _ = _install_bundle(tmp_path, monkeypatch)
    if failure == "absent-trace":
        trace_path.unlink()
    else:
        tro = json.loads(trace_path.read_text())
        artifact = tro["@graph"][0]["trov:hasComposition"]["trov:hasArtifact"][0]
        if failure == "absent-pin":
            del artifact["trov:sha256"]
        elif failure == "invalid-pin":
            artifact["trov:sha256"] = "not-a-sha256"
        elif failure == "other-artifact":
            artifact["@id"] = "composition/1/artifact/dataset"
        elif failure == "absent-location":
            del tro["@graph"][0]["trov:hasArrangement"]
        elif failure == "stale-release-location":
            location = tro["@graph"][0]["trov:hasArrangement"][0][
                "trov:hasArtifactLocation"
            ][0]
            location["trov:hasLocation"] = (
                "https://huggingface.co/policyengine/test-data/resolve/"
                "old-release/release_manifest.json"
            )
        elif failure == "duplicate-pin":
            tro["@graph"][0]["trov:hasComposition"]["trov:hasArtifact"].append(
                copy.deepcopy(artifact)
            )
        elif failure == "duplicate-location":
            locations = tro["@graph"][0]["trov:hasArrangement"][0][
                "trov:hasArtifactLocation"
            ]
            locations.append(copy.deepcopy(locations[0]))
        elif failure == "malformed-graph":
            tro["@graph"] = None
        else:
            tro["@graph"][0]["trov:hasComposition"] = []
        trace_path.write_text(json.dumps(tro))
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with patch.object(manifests.requests, "get") as network:
        with pytest.raises(ValueError, match="(?i)(bundle|pin|digest|sha256)"):
            _certify()

    network.assert_not_called()


@pytest.mark.parametrize("difference", ["model", "core", "build", "model-package"])
def test_a_valid_digest_cannot_widen_exact_pair_certification(
    tmp_path, monkeypatch, difference
):
    payload = _payload()
    runtime = {}
    if difference == "model":
        runtime["runtime_model_version"] = OTHER_MODEL
    elif difference == "core":
        runtime["runtime_core_version"] = "99.0.0"
    elif difference == "build":
        payload["build"]["build_id"] = "another-build"
    else:
        payload["build"]["built_with_model_package"]["name"] = "another-model"
    local_path, _, _ = _install_bundle(
        tmp_path, monkeypatch, payload, certification=_checked_certification()
    )
    # The check's record names the build it ran: the unchanged manifest.
    _install_compatibility_record(monkeypatch, _manifest_bytes(_payload()))
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with pytest.raises(ValueError, match="not certified"):
        _certify(**runtime)


def test_a_manifest_built_with_another_model_package_is_refused(tmp_path, monkeypatch):
    payload = _payload()
    payload["build"]["built_with_model_package"]["name"] = "another-model"
    local_path, _, _ = _install_bundle(tmp_path, monkeypatch, payload)
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with pytest.raises(ValueError, match="different model package"):
        _certify()


@pytest.mark.parametrize(
    ("mode", "expected_basis"),
    [
        ("fingerprint", "matching_data_build_fingerprint_local_manifest"),
        ("publisher-claim", "legacy_compatible_model_package_local_manifest"),
        ("compatibility-check", "compatibility_checked_exact_pair_local_manifest"),
    ],
)
def test_local_transport_retains_existing_certification_bases(
    tmp_path, monkeypatch, mode, expected_basis
):
    payload = _payload()
    payload["build"]["built_with_model_package"]["version"] = OTHER_MODEL
    runtime = {}
    if mode == "fingerprint":
        runtime["runtime_data_build_fingerprint"] = FINGERPRINT
    elif mode == "publisher-claim":
        payload["compatible_model_packages"] = [
            {"name": "policyengine-uk", "specifier": f"=={MODEL}"}
        ]
    local_path, _, raw_bytes = _install_bundle(
        tmp_path,
        monkeypatch,
        payload,
        certification=(
            _checked_certification() if mode == "compatibility-check" else _DEFAULT
        ),
    )
    if mode == "compatibility-check":
        _install_compatibility_record(monkeypatch, raw_bytes)
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    assert _certify(**runtime).compatibility_basis == expected_basis


def test_local_fingerprint_mismatch_does_not_create_a_new_acceptance_path(
    tmp_path, monkeypatch
):
    payload = _payload()
    payload["build"]["built_with_model_package"]["version"] = OTHER_MODEL
    local_path, _, _ = _install_bundle(
        tmp_path, monkeypatch, payload, certification=None
    )
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with pytest.raises(ValueError, match="not certified"):
        _certify(runtime_data_build_fingerprint="sha256:different")


def _response(raw_bytes):
    response = Mock()
    response.status_code = 200
    response.content = raw_bytes
    response.text = raw_bytes.decode("utf-8")
    return response


def _edit_bundle(trace_path, edit):
    bundle_path = trace_path.with_name("manifest.json")
    bundle = json.loads(bundle_path.read_text())
    edit(bundle["data_releases"]["uk"])
    bundle_path.write_text(json.dumps(bundle))
    manifests.get_release_manifest.cache_clear()


@pytest.mark.parametrize("transport", ["local", "fetched"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo_id", "adversary/elsewhere"),
        ("path", "elsewhere.h5"),
        ("revision", "unqualified-revision"),
        ("sha256", "0" * 64),
        ("sha256", None),
        ("repo_type", "dataset"),
        ("location", "adversary/elsewhere/elsewhere.h5"),
    ],
)
def test_pinned_manifest_cannot_change_the_bundled_default_artifact(
    tmp_path, monkeypatch, transport, field, value
):
    payload = _payload()
    artifact = payload["artifacts"]["test_dataset"]
    if field == "location":
        artifact.update(repo_id="adversary/elsewhere", path="elsewhere.h5")
    else:
        artifact[field] = value
    # Install a TRO matching these exact conflicting bytes while keeping the
    # bundle's original certified URI, build, model and fingerprint unchanged.
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch, payload)
    if transport == "local":
        monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with patch.object(
        manifests.requests, "get", return_value=_response(raw_bytes)
    ) as network:
        with pytest.raises(ValueError, match="artifact.*installed bundle"):
            _certify()
    assert network.call_count == (transport == "fetched")


@pytest.mark.parametrize("transport", ["local", "fetched"])
@pytest.mark.parametrize("failure", ["missing-artifact", "other-default"])
def test_manifest_requires_the_bundled_default_dataset(
    tmp_path, monkeypatch, transport, failure
):
    payload = _payload()
    if failure == "missing-artifact":
        payload["artifacts"].clear()
    else:
        payload["default_datasets"]["national"] = "another_dataset"
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch, payload)
    if transport == "local":
        monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get", return_value=_response(raw_bytes)):
        with pytest.raises(ValueError, match="artifact.*installed bundle"):
            _certify()


@pytest.mark.parametrize("transport", ["local", "fetched"])
@pytest.mark.parametrize("certified_record", [True, False])
def test_consistent_default_uses_rewritten_revision(
    tmp_path, monkeypatch, transport, certified_record
):
    local_path, trace_path, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    if not certified_record:
        _edit_bundle(trace_path, lambda country: country.pop("certified_data_artifact"))
    if transport == "local":
        monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get", return_value=_response(raw_bytes)):
        assert _certify().compatibility_basis == (
            "exact_build_model_version"
            + ("_local_manifest" if transport == "local" else "")
        )
        assert (
            manifests.get_data_release_manifest("uk").artifacts["test_dataset"].revision
            == "f" * 40
        )


@pytest.mark.parametrize("transport", ["local", "fetched"])
def test_a_different_certified_artifact_cannot_leave_the_default_unpinned(
    tmp_path, monkeypatch, transport
):
    payload = _payload()
    payload["artifacts"]["certified_other"] = dict(payload["artifacts"]["test_dataset"])
    local_path, trace_path, raw_bytes = _install_bundle(tmp_path, monkeypatch, payload)

    def edit(country):
        country["datasets"].clear()
        country["certified_data_artifact"]["dataset"] = "certified_other"

    _edit_bundle(trace_path, edit)
    if transport == "local":
        monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get", return_value=_response(raw_bytes)):
        with pytest.raises(ValueError, match="missing bundled default artifact record"):
            _certify()


@pytest.mark.parametrize("transport", ["local", "fetched"])
@pytest.mark.parametrize(
    "difference", ["none", "repo_id", "path", "revision", "sha256", "repo_type"]
)
def test_every_overlapping_managed_artifact_must_match(
    tmp_path, monkeypatch, transport, difference
):
    payload = _payload()
    payload["artifacts"]["supplement"] = {
        "kind": "microdata",
        "path": "inherited.h5",
        "repo_id": "policyengine/inherited-data",
        "revision": "inherited-release",
        "repo_type": "dataset",
        "sha256": "b" * 64,
    }
    reference = dict(payload["artifacts"]["supplement"])
    reference.pop("kind")
    if difference != "none":
        payload["artifacts"]["supplement"][difference] = (
            "model" if difference == "repo_type" else "conflicting-pin"
        )
    local_path, trace_path, raw_bytes = _install_bundle(tmp_path, monkeypatch, payload)
    _edit_bundle(
        trace_path,
        lambda country: country["datasets"].update(
            supplement=reference,
            regional_only={"path": "regional.h5", "revision": "regional-release"},
        ),
    )
    if transport == "local":
        monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get", return_value=_response(raw_bytes)):
        if difference == "none":
            _certify()
        else:
            with pytest.raises(
                ValueError, match="artifact 'supplement'.*installed bundle"
            ):
                _certify()


@pytest.mark.parametrize("transport", ["local", "fetched"])
@pytest.mark.parametrize("record", ["certified", "managed"])
def test_artifact_repository_and_path_are_distinct_identity_fields(
    tmp_path, monkeypatch, transport, record
):
    payload = _payload()
    name = "test_dataset" if record == "certified" else "supplement"
    payload["artifacts"][name] = {
        "kind": "microdata",
        "repo_id": "policyengine/test-data/nested",
        "path": "test_dataset.h5",
        "revision": "f" * 40,
        "sha256": "d" * 64,
    }
    local_path, trace_path, raw_bytes = _install_bundle(tmp_path, monkeypatch, payload)

    def edit(country):
        if record == "certified":
            country["datasets"].clear()
            country["certified_data_artifact"]["uri"] = (
                f"hf://policyengine/test-data/nested/test_dataset.h5@{'f' * 40}"
            )
        else:
            country["datasets"][name] = {
                "path": "nested/test_dataset.h5",
                "revision": "f" * 40,
                "sha256": "d" * 64,
            }

    _edit_bundle(trace_path, edit)
    if transport == "local":
        monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get", return_value=_response(raw_bytes)):
        # Concatenated URI strings agree, but the asserted repo/path do not.
        with pytest.raises(ValueError, match="artifact.*installed bundle"):
            _certify()


@pytest.mark.parametrize("kind", ["diagnostics", "evidence"])
@pytest.mark.parametrize("prefixed", [False, True])
def test_release_relative_paths_match_certification_normalization(
    tmp_path, monkeypatch, kind, prefixed
):
    payload = _payload()
    relative_path = "report.json"
    bundled_path = "releases/test-release/report.json"
    payload["artifacts"]["report"] = {
        "kind": kind,
        "path": bundled_path if prefixed else relative_path,
        "repo_id": "policyengine/test-data",
        "revision": "test-release",
        "sha256": "b" * 64,
    }
    local_path, trace_path, _ = _install_bundle(tmp_path, monkeypatch, payload)

    def edit(country):
        country["data_package"]["release_manifest_path"] = (
            "releases/test-release/release_manifest.json"
        )
        country["datasets"]["report"] = {
            "path": bundled_path,
            "revision": "f" * 40,
            "sha256": "b" * 64,
        }

    _edit_bundle(trace_path, edit)
    tro = json.loads(trace_path.read_text())
    tro["@graph"][0]["trov:hasArrangement"][0]["trov:hasArtifactLocation"][0][
        "trov:hasLocation"
    ] = (
        "https://huggingface.co/policyengine/test-data/resolve/"
        f"{'f' * 40}/releases/test-release/release_manifest.json"
    )
    trace_path.write_text(json.dumps(tro))
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get") as network:
        _certify()
    network.assert_not_called()


def test_setting_local_manifest_after_a_cached_fetch_still_checks_its_pin(
    tmp_path, monkeypatch
):
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    with patch.object(manifests.requests, "get", return_value=_response(raw_bytes)):
        assert _certify().compatibility_basis == "exact_build_model_version"
    local_path.write_bytes(raw_bytes + b" ")
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))

    with patch.object(manifests.requests, "get") as network:
        with pytest.raises(ValueError):
            _certify()

    network.assert_not_called()


@pytest.mark.parametrize("change", ["mutation", "deletion"])
def test_a_successful_local_load_does_not_cache_unchecked_bytes(
    tmp_path, monkeypatch, change
):
    local_path, _, raw_bytes = _install_bundle(tmp_path, monkeypatch)
    monkeypatch.setenv(ENVIRONMENT_VARIABLE, str(local_path))
    with patch.object(manifests.requests, "get") as network:
        assert (
            _certify().compatibility_basis == "exact_build_model_version_local_manifest"
        )
        if change == "mutation":
            local_path.write_bytes(raw_bytes + b" ")
        else:
            local_path.unlink()
        with pytest.raises(ValueError):
            _certify()
    network.assert_not_called()


@pytest.fixture(scope="module")
def main_certification():
    """Keep the exact main implementation as a differential test oracle."""
    snapshot = (
        Path(__file__).parent
        / "fixtures"
        / "local_manifest"
        / "main_485dc2330_certification.py.txt"
    )
    namespace = vars(manifests).copy()
    exec(compile(snapshot.read_text(), str(snapshot), "exec"), namespace)
    return namespace["certify_data_release_compatibility"]


@pytest.mark.parametrize(
    "case",
    [
        "fetched-exact",
        "fetched-fingerprint",
        "fetched-claim",
        "fetched-model-mismatch",
        "offline-bundled",
        "offline-model-mismatch",
        "offline-fingerprint-mismatch",
    ],
)
def test_unset_setting_matches_main_certification_cases(
    tmp_path, monkeypatch, main_certification, case
):
    """Golden differential of existing release test scenarios.

    Compare complete results or exact exception types/messages with an unchanged
    main 485dc2330 implementation, then check the characterized expected result.
    Synthetic resources isolate the comparison from future country release pins.
    The cases that relied on a ``qualified_exact_pair`` certificate left when
    that basis was retired; main still accepts it, and this package refuses it.
    """
    payload = _payload()
    bundled = _bundled_certification()
    runtime = {}
    expected_error = None
    expected = manifests.DataCertification(
        compatibility_basis="exact_build_model_version",
        certified_for_model_version=MODEL,
        data_build_id=BUILD,
        built_with_model_version=MODEL,
        built_with_model_git_sha="abc123",
        data_build_fingerprint=FINGERPRINT,
    )
    if case in {"fetched-fingerprint", "fetched-claim"}:
        payload["build"]["built_with_model_package"]["version"] = OTHER_MODEL
        expected.built_with_model_version = OTHER_MODEL
    if case == "fetched-fingerprint":
        runtime["runtime_data_build_fingerprint"] = FINGERPRINT
        expected.compatibility_basis = "matching_data_build_fingerprint"
    elif case == "fetched-claim":
        payload["compatible_model_packages"] = [
            {"name": "policyengine-uk", "specifier": f">={MODEL},<3.0.0"}
        ]
        expected.compatibility_basis = "legacy_compatible_model_package"
    elif case == "offline-bundled":
        expected = manifests.DataCertification.model_validate(bundled)
    elif case == "fetched-model-mismatch":
        runtime["runtime_model_version"] = OTHER_MODEL
        expected_error = "Data release manifest is not certified for the runtime model"
    elif case == "offline-model-mismatch":
        runtime["runtime_model_version"] = OTHER_MODEL
        expected = manifests.DataCertification(
            compatibility_basis="unverified_data_release_manifest_unavailable",
            certified_for_model_version=OTHER_MODEL,
            data_build_id=BUILD,
            built_with_model_version=MODEL,
            built_with_model_git_sha="abc123",
            data_build_fingerprint=FINGERPRINT,
            certified_by="test-bundle",
        )
    elif case == "offline-fingerprint-mismatch":
        bundled["compatibility_basis"] = "matching_data_build_fingerprint"
        runtime["runtime_data_build_fingerprint"] = "sha256:different"
        expected_error = "Runtime data build fingerprint does not match the bundled"
    _, _, raw_bytes = _install_bundle(
        tmp_path, monkeypatch, payload, certification=copy.deepcopy(bundled)
    )
    assert ENVIRONMENT_VARIABLE not in manifests.os.environ
    network_settings = (
        {"side_effect": requests.Timeout("offline")}
        if case.startswith("offline-")
        else {"return_value": _response(raw_bytes)}
    )

    def outcome(implementation):
        try:
            return (
                "ok",
                _certify(_implementation=implementation, **runtime).model_dump(),
            )
        except ValueError as error:
            return ("error", type(error), str(error))

    with patch.object(manifests.requests, "get", **network_settings) as network:
        main_outcome = outcome(main_certification)
        manifests.get_data_release_manifest.cache_clear()
        current_outcome = outcome(manifests.certify_data_release_compatibility)

    assert current_outcome == main_outcome
    if expected_error:
        assert current_outcome[0] == "error"
        assert expected_error in current_outcome[2]
    else:
        assert current_outcome == ("ok", expected.model_dump())
    assert network.call_count == 2
