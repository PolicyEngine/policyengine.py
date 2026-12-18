"""Tests for the compatibility check of one data build against one model version.

The check downloads the build's H5 files and the model wheel, reads the
stored columns, reads the build model's variables in a throwaway
environment, and runs a 2,000-household sample under the new model in
another. Every download and subprocess is replaced here, so no test
reaches Hugging Face, PyPI or uv.
"""

import hashlib
import json
import math
import subprocess
from pathlib import Path
from types import SimpleNamespace

import h5py
import pandas as pd
import pytest

from policyengine.provenance import compatibility_check, compatibility_probe
from policyengine.provenance.certification import parse_manifest_uri
from policyengine.provenance.compatibility_check import (
    HEADLINE_VARIABLES,
    CompatibilityCheckError,
    check_build_compatibility,
    probe_command,
    probe_environment,
    total_problems,
)
from policyengine.provenance.compatibility_probe import (
    CHECK_IN_PROGRESS_BASIS,
    SAMPLE_HOUSEHOLDS,
    SAMPLE_METHOD,
    SAMPLE_SALT,
    household_ids_sha256,
    replace_certificate_lookup,
    run_probe,
    sample_household_ids,
    weighted_totals,
)
from policyengine.provenance.compatibility_record import (
    BASIS_COMPATIBILITY_CHECKED,
    CompatibilityRecord,
    compatibility_record_problems,
    compatibility_records_path,
    matching_compatibility_record,
    read_compatibility_records,
    write_compatibility_records,
)
from policyengine.provenance.manifest import DataReleaseManifest

UK_TAG = "uk-frs-calibration-attempt-20261122T100732Z-b891aa69"
UK_MANIFEST_URI = (
    "hf://dataset/policyengine/populace-uk-private"
    f"@{UK_TAG}/releases/{UK_TAG}/release_manifest.json"
)
UK_DATASET = "microcosm_uk_2024_25"
BUILD_MODEL_VERSION = "2.179.2"
TARGET_MODEL_VERSION = "2.180.0"
CORE_VERSION = "3.34.10"
#: A newer core than the one the build was made with.
OTHER_CORE_VERSION = "3.47.0"
WHEEL_BYTES = b"policyengine-uk wheel"
WHEEL_URL = (
    "https://files.pythonhosted.org/packages/aa/bb/"
    f"policyengine_uk-{TARGET_MODEL_VERSION}-py3-none-any.whl"
)
MANIFEST_SHA256 = "e" * 64
UK_TOTALS = {
    "household_net_income": 1_200_000.0,
    "income_tax": 150_000.0,
    "universal_credit": 20_000.0,
    "child_benefit": 5_000.0,
    "state_pension": 40_000.0,
    "pension_credit": 3_000.0,
    "housing_benefit": 4_000.0,
}
#: Stored in the file and defined by the build model only.
DROPPED_COLUMN = "retired_input"
#: Stored in the file and defined by neither model.
NEVER_MODELLED_COLUMN = "microcosm_area_code"
#: An input of the target model only, which the file does not store.
NEW_INPUT = "new_target_input"


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _uk_h5(path: Path, *, extra_household_columns: tuple[str, ...] = ()) -> Path:
    with pd.HDFStore(path, mode="w") as store:
        store.put("time_period", pd.Series([2024]), format="table")
        store.put(
            "person",
            pd.DataFrame(
                {
                    "person_id": [1.0, 2.0, 3.0],
                    "person_benunit_id": [1.0, 2.0, 3.0],
                    "person_household_id": [1.0, 2.0, 3.0],
                    "age": [30.0, 70.0, 45.0],
                    "employment_income": [20_000.0, 0.0, 35_000.0],
                }
            ),
            format="table",
        )
        store.put("benunit", pd.DataFrame({"benunit_id": [1.0, 2.0, 3.0]}))
        household = {
            "household_id": [1.0, 2.0, 3.0],
            "household_weight": [100.0, 120.0, 80.0],
        }
        for column in extra_household_columns:
            household[column] = [1.0, 2.0, 3.0]
        store.put("household", pd.DataFrame(household), format="table")
    return path


STORED_COLUMNS = [
    "age",
    "benunit_id",
    "employment_income",
    "household_id",
    "household_weight",
    "person_benunit_id",
    "person_household_id",
    "person_id",
]
TARGET_VARIABLES = sorted(
    [*STORED_COLUMNS, NEW_INPUT, *UK_TOTALS] + ["benunit_weight", "person_weight"]
)
TARGET_INPUTS = sorted([*STORED_COLUMNS, NEW_INPUT])
BUILD_VARIABLES = sorted([*TARGET_VARIABLES, DROPPED_COLUMN])
BUILD_INPUTS = sorted([*STORED_COLUMNS, DROPPED_COLUMN])


def _uk_manifest(h5_sha256: str, **build_overrides) -> DataReleaseManifest:
    build = {
        "build_id": UK_TAG,
        "built_at": "2026-11-22T17:14:41.779575+00:00",
        "built_with_model_package": {
            "name": "policyengine-uk",
            "version": BUILD_MODEL_VERSION,
        },
        "built_with_core_package": {
            "name": "policyengine-core",
            "version": CORE_VERSION,
        },
        **build_overrides,
    }
    return DataReleaseManifest.model_validate(
        {
            "schema_version": 1,
            "data_package": {"name": "microcosm-data", "version": "0.1.0"},
            "compatible_model_packages": [
                {"name": "policyengine-uk", "specifier": f"=={BUILD_MODEL_VERSION}"}
            ],
            "compatible_core_packages": [
                {"name": "policyengine-core", "specifier": f"=={CORE_VERSION}"}
            ],
            "default_datasets": {"national": UK_DATASET},
            "build": build,
            "artifacts": {
                UK_DATASET: {
                    "kind": "microdata",
                    "path": f"{UK_DATASET}.h5",
                    "repo_id": "policyengine/populace-uk-private",
                    "repo_type": "dataset",
                    "revision": UK_TAG,
                    "sha256": h5_sha256,
                },
                "calibration_diagnostics": {
                    "kind": "diagnostics",
                    "path": "calibration_diagnostics.json",
                    "repo_id": "policyengine/populace-uk-private",
                    "repo_type": "dataset",
                    "revision": UK_TAG,
                    "sha256": "c" * 64,
                },
            },
        }
    )


def _bundle(tmp_path: Path) -> Path:
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(
        json.dumps(
            {
                "packages": {
                    "policyengine-core": {
                        "name": "policyengine-core",
                        "version": CORE_VERSION,
                    },
                    "spm-calculator": {"name": "spm-calculator", "version": "1.1.0"},
                }
            }
        )
    )
    return bundle_path


class FakeUv:
    """Answers the build-model read and the probe as uv would."""

    def __init__(self, *, target_variables=None, probe_result=None):
        self.commands: list[list[str]] = []
        self.environments: list[dict] = []
        self.requests: list[dict] = []
        self.target_variables = target_variables or TARGET_VARIABLES
        self.probe_result = probe_result

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        self.environments.append(kwargs.get("env") or {})
        if "-c" in command:
            surface = {
                "model_version": BUILD_MODEL_VERSION,
                "core_version": CORE_VERSION,
                "variables": BUILD_VARIABLES,
                "inputs": BUILD_INPUTS,
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(surface), "")
        request = json.loads(Path(command[-1]).read_text())
        self.requests.append(request)
        result = self.probe_result or {
            "model_version": TARGET_MODEL_VERSION,
            "core_version": CORE_VERSION,
            "policyengine_version": "6.20.5",
            "variables": self.target_variables,
            "inputs": [name for name in TARGET_INPUTS if name in self.target_variables],
            "input_aliases": {},
            "artifacts": {
                name: {
                    "households": 3,
                    "sample_households": 3,
                    "sample_household_ids_sha256": household_ids_sha256([1, 2, 3]),
                    "totals": dict(UK_TOTALS),
                }
                for name in request["artifacts"]
            },
        }
        Path(request["result_path"]).write_text(json.dumps(result))
        return subprocess.CompletedProcess(command, 0, "", "")


class FakeDownloads:
    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, url: str, destination: Path, headers: dict) -> None:
        self.requests.append((url, headers))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.files[url])


def _h5_url() -> str:
    return (
        "https://huggingface.co/datasets/policyengine/populace-uk-private/"
        f"resolve/{UK_TAG}/{UK_DATASET}.h5"
    )


def _check(
    tmp_path: Path,
    monkeypatch,
    *,
    uv: FakeUv | None = None,
    h5_bytes: bytes | None = None,
    manifest_h5_sha256: str | None = None,
    wheel_sha256: str | None = None,
    model_version: str = TARGET_MODEL_VERSION,
    manifest: DataReleaseManifest | None = None,
    core_version: str | None = None,
):
    source = _uk_h5(tmp_path / "source.h5", extra_household_columns=(DROPPED_COLUMN,))
    # The never-modelled column is stored too.
    with pd.HDFStore(source, mode="a") as store:
        household = store.select("household")
        household[NEVER_MODELLED_COLUMN] = [7.0, 8.0, 9.0]
        store.put("household", household, format="table")
    stored = source.read_bytes()
    served = stored if h5_bytes is None else h5_bytes
    manifest = manifest or _uk_manifest(manifest_h5_sha256 or _sha256(stored))
    monkeypatch.setattr(
        compatibility_check,
        "fetch_release_manifest",
        lambda uri, token=None: (manifest, MANIFEST_SHA256, parse_manifest_uri(uri)),
    )
    monkeypatch.setattr(
        compatibility_check, "require_tagged_layout", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        compatibility_check,
        "fetch_pypi_wheel_metadata",
        lambda name, version: {
            "sha256": wheel_sha256 or _sha256(WHEEL_BYTES),
            "url": WHEEL_URL,
        },
    )
    uv = uv or FakeUv()
    downloads = FakeDownloads({_h5_url(): served, WHEEL_URL: WHEEL_BYTES})
    record = check_build_compatibility(
        country="uk",
        manifest_uri=UK_MANIFEST_URI,
        model_version=model_version,
        core_version=core_version,
        work_dir=tmp_path / "work",
        policyengine_source=tmp_path / "checkout",
        bundle_path=_bundle(tmp_path),
        run=uv,
        download=downloads,
    )
    return record, uv, downloads


class TestSampleHouseholdIds:
    def test__given_more_households_than_the_sample__then_keeps_lowest_ranked(
        self,
    ):
        household_ids = list(range(1, 5001))

        sample = sample_household_ids(household_ids)

        ranked = sorted(
            household_ids,
            key=lambda household_id: hashlib.sha256(
                f"{SAMPLE_SALT}:{household_id}".encode()
            ).hexdigest(),
        )
        assert SAMPLE_HOUSEHOLDS == 2000
        assert len(sample) == SAMPLE_HOUSEHOLDS
        assert sample == sorted(ranked[:SAMPLE_HOUSEHOLDS])

    def test__given_ids_in_another_order__then_draws_the_same_sample(self):
        household_ids = list(range(1, 5001))

        assert sample_household_ids(household_ids) == sample_household_ids(
            list(reversed(household_ids))
        )

    def test__given_whole_number_floats__then_reads_them_as_integers(self):
        assert sample_household_ids([3.0, 1.0, 2.0]) == [1, 2, 3]

    def test__given_fewer_households_than_the_sample__then_keeps_all(self):
        assert sample_household_ids([5, 9, 7], size=10) == [5, 7, 9]

    def test__given_repeated_ids__then_refuses(self):
        with pytest.raises(ValueError, match="repeat"):
            sample_household_ids([1, 2.0, 2])

    def test__given_fractional_id__then_refuses(self):
        with pytest.raises(ValueError, match="whole number"):
            sample_household_ids([1, 1.5])

    def test__given_ids__then_digest_covers_sorted_decimal_ids(self):
        assert household_ids_sha256([3, 1.0, 2]) == _sha256(b"1\n2\n3")


class TestTotalProblems:
    def test__given_positive_totals__then_none(self):
        assert total_problems(UK_TOTALS, HEADLINE_VARIABLES["uk"]) == []

    @pytest.mark.parametrize(
        ("value", "reason"),
        [(0.0, "not positive"), (-1.0, "not positive"), (math.nan, "not finite")],
    )
    def test__given_bad_total__then_names_it(self, value, reason):
        totals = {**UK_TOTALS, "pension_credit": value}

        problems = total_problems(totals, HEADLINE_VARIABLES["uk"])

        assert len(problems) == 1
        assert "pension_credit" in problems[0]
        assert reason in problems[0]

    def test__given_missing_total__then_names_it(self):
        totals = {
            name: value for name, value in UK_TOTALS.items() if name != "income_tax"
        }

        problems = total_problems(totals, HEADLINE_VARIABLES["uk"])

        assert problems == ["income_tax: no total"]

    def test__headline_variables_follow_the_agreed_lists(self):
        assert HEADLINE_VARIABLES["uk"] == (
            "household_net_income",
            "income_tax",
            "universal_credit",
            "child_benefit",
            "state_pension",
            "pension_credit",
            "housing_benefit",
        )
        assert HEADLINE_VARIABLES["us"] == (
            "household_net_income",
            "income_tax",
            "snap",
            "ssi",
            "social_security",
        )


class TestProbeCommand:
    def test__given_pins__then_installs_exactly_them_from_pypi_in_isolation(
        self, tmp_path
    ):
        command = probe_command(
            policyengine_source=tmp_path / "checkout",
            wheel_path=tmp_path / "policyengine_uk-2.180.0-py3-none-any.whl",
            core_version=CORE_VERSION,
            extra_requirements=["spm-calculator==1.1.0"],
            request_path=tmp_path / "request.json",
        )

        assert command[:6] == [
            "uv",
            "run",
            "--isolated",
            "--no-project",
            "--no-config",
            "--default-index",
        ]
        assert command[6] == "https://pypi.org/simple"
        # The checkout is installed editable, so the run imports its current
        # source rather than a wheel uv built from it earlier and cached.
        editable = [
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--with-editable"
        ]
        assert editable == [str(tmp_path / "checkout")]
        requirements = [
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--with"
        ]
        assert requirements == [
            str(tmp_path / "policyengine_uk-2.180.0-py3-none-any.whl"),
            f"policyengine-core=={CORE_VERSION}",
            "spm-calculator==1.1.0",
        ]
        assert command[-5:] == [
            "python",
            "-I",
            "-m",
            "policyengine.provenance.compatibility_probe",
            str(tmp_path / "request.json"),
        ]

    def test__given_caller_environment__then_drops_tokens_and_uv_settings(self):
        environment = probe_environment(
            {
                "PATH": "/bin",
                "VIRTUAL_ENV": "/somewhere/.venv",
                "UV_INDEX_URL": "https://mirror.invalid/simple",
                "UV_CACHE_DIR": "/cache",
                "HUGGING_FACE_TOKEN": "secret",
                "HF_TOKEN": "secret",
                "HUGGINGFACE_HUB_TOKEN": "secret",
                "POLICYENGINE_UK_DATA_MANIFEST_FILE": "/manifest.json",
            }
        )

        assert environment == {
            "PATH": "/bin",
            "UV_CACHE_DIR": "/cache",
            "POLICYENGINE_SKIP_COUNTRY_IMPORTS": "1",
        }


class TestCheckBuildCompatibility:
    def test__given_compatible_build__then_writes_record(self, tmp_path, monkeypatch):
        record, uv, downloads = _check(
            tmp_path,
            monkeypatch,
            uv=FakeUv(target_variables=[*TARGET_VARIABLES, DROPPED_COLUMN]),
        )

        assert isinstance(record, CompatibilityRecord)
        assert record.compatibility_basis == BASIS_COMPATIBILITY_CHECKED
        assert record.country == "uk"
        assert record.manifest_uri == UK_MANIFEST_URI
        assert record.manifest_sha256 == MANIFEST_SHA256
        assert record.build == UK_TAG
        assert record.built_with_model_version == BUILD_MODEL_VERSION
        assert record.built_with_core_version == CORE_VERSION
        assert record.model_package.name == "policyengine-uk"
        assert record.model_package.version == TARGET_MODEL_VERSION
        assert record.model_package.wheel_sha256 == _sha256(WHEEL_BYTES)
        assert record.model_package.wheel_url == WHEEL_URL
        assert record.core_version == CORE_VERSION
        assert record.policyengine_version == "6.20.5"
        assert record.sample.method == SAMPLE_METHOD
        assert record.sample.salt == SAMPLE_SALT
        assert record.sample.size == SAMPLE_HOUSEHOLDS
        assert record.headline_variables == list(HEADLINE_VARIABLES["uk"])
        assert list(record.artifacts) == [UK_DATASET]
        artifact = record.artifacts[UK_DATASET]
        assert artifact.path == f"{UK_DATASET}.h5"
        assert artifact.revision == UK_TAG
        assert artifact.year == 2024
        assert artifact.households == 3
        assert artifact.sample_households == 3
        assert artifact.totals == UK_TOTALS
        assert record.never_modelled_columns == [NEVER_MODELLED_COLUMN]
        assert record.defaulted_inputs == [NEW_INPUT]
        # Only the microdata H5 and the wheel are downloaded.
        assert [url for url, _ in downloads.requests] == [WHEEL_URL, _h5_url()]

    def test__given_check__then_probe_runs_the_verified_wheel_and_core(
        self, tmp_path, monkeypatch
    ):
        _, uv, _ = _check(
            tmp_path,
            monkeypatch,
            uv=FakeUv(target_variables=[*TARGET_VARIABLES, DROPPED_COLUMN]),
        )

        build_read, probe = uv.commands
        assert f"policyengine-uk=={BUILD_MODEL_VERSION}" in build_read
        assert "--exclude-newer" in build_read
        wheel_argument = probe[probe.index(str(tmp_path / "checkout")) + 2]
        assert Path(wheel_argument).name == WHEEL_URL.rsplit("/", 1)[1]
        assert Path(wheel_argument).read_bytes() == WHEEL_BYTES
        assert f"policyengine-core=={CORE_VERSION}" in probe
        assert not any("spm-calculator" in argument for argument in probe)
        assert uv.environments[1]["POLICYENGINE_SKIP_COUNTRY_IMPORTS"] == "1"
        (request,) = uv.requests
        assert request["country"] == "uk"
        assert request["model_version"] == TARGET_MODEL_VERSION
        assert request["core_version"] == CORE_VERSION
        assert request["sample_size"] == SAMPLE_HOUSEHOLDS
        assert request["headline_variables"] == list(HEADLINE_VARIABLES["uk"])
        assert request["artifacts"][UK_DATASET]["year"] == 2024
        assert Path(request["artifacts"][UK_DATASET]["path"]).is_file()

    def test__given_column_the_new_model_dropped__then_refuses(
        self, tmp_path, monkeypatch
    ):
        with pytest.raises(CompatibilityCheckError, match=DROPPED_COLUMN):
            _check(tmp_path, monkeypatch)

    def test__given_h5_bytes_differ_from_manifest__then_refuses(
        self, tmp_path, monkeypatch
    ):
        with pytest.raises(CompatibilityCheckError, match="SHA-256"):
            _check(tmp_path, monkeypatch, manifest_h5_sha256="0" * 64)

    def test__given_wheel_bytes_differ_from_pypi__then_refuses(
        self, tmp_path, monkeypatch
    ):
        with pytest.raises(CompatibilityCheckError, match="wheel"):
            _check(tmp_path, monkeypatch, wheel_sha256="0" * 64)

    @pytest.mark.parametrize("core_version", [None, CORE_VERSION])
    def test__given_the_builds_own_model_and_core__then_refuses(
        self, tmp_path, monkeypatch, core_version
    ):
        # Without a named core, the check runs the bundle's pin, which is the
        # build's own core here.
        with pytest.raises(CompatibilityCheckError, match="built with"):
            _check(
                tmp_path,
                monkeypatch,
                model_version=BUILD_MODEL_VERSION,
                core_version=core_version,
            )

    def test__given_the_builds_own_model_on_another_core__then_checks_it(
        self, tmp_path, monkeypatch
    ):
        uv = FakeUv()
        uv.probe_result = {
            "model_version": BUILD_MODEL_VERSION,
            "core_version": OTHER_CORE_VERSION,
            "policyengine_version": "6.20.5",
            # The build model compared with itself: nothing is dropped.
            "variables": BUILD_VARIABLES,
            "inputs": BUILD_INPUTS,
            "input_aliases": {},
            "artifacts": {
                UK_DATASET: {
                    "households": 3,
                    "sample_households": 3,
                    "sample_household_ids_sha256": household_ids_sha256([1, 2, 3]),
                    "totals": dict(UK_TOTALS),
                }
            },
        }

        record, uv, _ = _check(
            tmp_path,
            monkeypatch,
            uv=uv,
            model_version=BUILD_MODEL_VERSION,
            core_version=OTHER_CORE_VERSION,
        )

        assert record.model_package.version == BUILD_MODEL_VERSION
        assert record.core_version == OTHER_CORE_VERSION
        assert record.build == UK_TAG
        assert record.built_with_model_version == BUILD_MODEL_VERSION
        assert record.built_with_core_version == CORE_VERSION
        assert record.compatibility_basis == BASIS_COMPATIBILITY_CHECKED
        build_read, probe = uv.commands
        assert f"policyengine-core=={OTHER_CORE_VERSION}" in probe
        (request,) = uv.requests
        assert request["model_version"] == BUILD_MODEL_VERSION
        assert request["core_version"] == OTHER_CORE_VERSION

    def test__given_build_records_no_core__then_refuses(self, tmp_path, monkeypatch):
        manifest = _uk_manifest("0" * 64, built_with_core_package=None)

        with pytest.raises(CompatibilityCheckError, match="core"):
            _check(tmp_path, monkeypatch, manifest=manifest)

    def test__given_microdata_without_sha256__then_refuses(self, tmp_path, monkeypatch):
        manifest = _uk_manifest("0" * 64)
        manifest.artifacts[UK_DATASET].sha256 = None

        with pytest.raises(CompatibilityCheckError, match="sha256"):
            _check(tmp_path, monkeypatch, manifest=manifest)

    def test__given_zero_total__then_refuses(self, tmp_path, monkeypatch):
        result = {
            "model_version": TARGET_MODEL_VERSION,
            "core_version": CORE_VERSION,
            "policyengine_version": "6.20.5",
            "variables": [*TARGET_VARIABLES, DROPPED_COLUMN],
            "inputs": TARGET_INPUTS,
            "input_aliases": {},
            "artifacts": {
                UK_DATASET: {
                    "households": 3,
                    "sample_households": 3,
                    "sample_household_ids_sha256": household_ids_sha256([1, 2, 3]),
                    "totals": {**UK_TOTALS, "housing_benefit": 0.0},
                }
            },
        }

        with pytest.raises(CompatibilityCheckError, match="housing_benefit"):
            _check(tmp_path, monkeypatch, uv=FakeUv(probe_result=result))

    def test__given_probe_ran_another_model__then_refuses(self, tmp_path, monkeypatch):
        result = {
            "model_version": "2.180.1",
            "core_version": CORE_VERSION,
            "policyengine_version": "6.20.5",
            "variables": [*TARGET_VARIABLES, DROPPED_COLUMN],
            "inputs": TARGET_INPUTS,
            "input_aliases": {},
            "artifacts": {},
        }

        with pytest.raises(CompatibilityCheckError, match="2.180.1"):
            _check(tmp_path, monkeypatch, uv=FakeUv(probe_result=result))

    def test__given_sample_smaller_than_expected__then_refuses(
        self, tmp_path, monkeypatch
    ):
        result = {
            "model_version": TARGET_MODEL_VERSION,
            "core_version": CORE_VERSION,
            "policyengine_version": "6.20.5",
            "variables": [*TARGET_VARIABLES, DROPPED_COLUMN],
            "inputs": TARGET_INPUTS,
            "input_aliases": {},
            "artifacts": {
                UK_DATASET: {
                    "households": 3,
                    "sample_households": 2,
                    "sample_household_ids_sha256": household_ids_sha256([1, 2]),
                    "totals": dict(UK_TOTALS),
                }
            },
        }

        with pytest.raises(CompatibilityCheckError, match="sample"):
            _check(tmp_path, monkeypatch, uv=FakeUv(probe_result=result))

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            ("no_policyengine_version", "policyengine_version"),
            ("entry_not_a_mapping", UK_DATASET),
            ("no_sample_digest", "sample_household_ids_sha256"),
        ],
    )
    def test__given_malformed_probe_result__then_refuses_with_a_reason(
        self, tmp_path, monkeypatch, change, reason
    ):
        result = {
            "model_version": TARGET_MODEL_VERSION,
            "core_version": CORE_VERSION,
            "policyengine_version": "6.20.5",
            "variables": [*TARGET_VARIABLES, DROPPED_COLUMN],
            "inputs": TARGET_INPUTS,
            "input_aliases": {},
            "artifacts": {
                UK_DATASET: {
                    "households": 3,
                    "sample_households": 3,
                    "sample_household_ids_sha256": household_ids_sha256([1, 2, 3]),
                    "totals": dict(UK_TOTALS),
                }
            },
        }
        if change == "no_policyengine_version":
            del result["policyengine_version"]
        elif change == "entry_not_a_mapping":
            result["artifacts"][UK_DATASET] = "not a mapping"
        else:
            del result["artifacts"][UK_DATASET]["sample_household_ids_sha256"]

        with pytest.raises(CompatibilityCheckError, match=reason):
            _check(tmp_path, monkeypatch, uv=FakeUv(probe_result=result))

    def test__given_core_version__then_runs_that_core(self, tmp_path, monkeypatch):
        uv = FakeUv(
            target_variables=[*TARGET_VARIABLES, DROPPED_COLUMN],
            probe_result=None,
        )
        uv.probe_result = {
            "model_version": TARGET_MODEL_VERSION,
            "core_version": "3.35.0",
            "policyengine_version": "6.20.5",
            "variables": [*TARGET_VARIABLES, DROPPED_COLUMN],
            "inputs": TARGET_INPUTS,
            "input_aliases": {},
            "artifacts": {
                UK_DATASET: {
                    "households": 3,
                    "sample_households": 3,
                    "sample_household_ids_sha256": household_ids_sha256([1, 2, 3]),
                    "totals": dict(UK_TOTALS),
                }
            },
        }

        record, uv, _ = _check(tmp_path, monkeypatch, uv=uv, core_version="3.35.0")

        assert record.core_version == "3.35.0"
        assert "policyengine-core==3.35.0" in uv.commands[1]


class TestCompatibilityRecords:
    def _record(self, **overrides) -> CompatibilityRecord:
        payload = {
            "country": "uk",
            "manifest_uri": UK_MANIFEST_URI,
            "manifest_sha256": MANIFEST_SHA256,
            "release": None,
            "build": UK_TAG,
            "built_with_model_version": BUILD_MODEL_VERSION,
            "built_with_core_version": CORE_VERSION,
            "model_package": {
                "name": "policyengine-uk",
                "version": TARGET_MODEL_VERSION,
                "wheel_sha256": _sha256(WHEEL_BYTES),
                "wheel_url": WHEEL_URL,
            },
            "core_version": CORE_VERSION,
            "policyengine_version": "6.20.5",
            "sample": {
                "method": SAMPLE_METHOD,
                "salt": SAMPLE_SALT,
                "size": SAMPLE_HOUSEHOLDS,
            },
            "headline_variables": list(HEADLINE_VARIABLES["uk"]),
            "artifacts": {
                UK_DATASET: {
                    "path": f"{UK_DATASET}.h5",
                    "revision": UK_TAG,
                    "sha256": "a" * 64,
                    "year": 2024,
                    "households": 3,
                    "sample_households": 3,
                    "sample_household_ids_sha256": "b" * 64,
                    "totals": UK_TOTALS,
                }
            },
            "never_modelled_columns": [],
            "defaulted_inputs": [],
            "checked_at": "2026-12-03T00:00:00Z",
            **overrides,
        }
        return CompatibilityRecord.model_validate(payload)

    def _binding(self, **overrides) -> dict:
        return {
            "country": "uk",
            "manifest_sha256": MANIFEST_SHA256,
            "build": UK_TAG,
            "model_package": "policyengine-uk",
            "model_version": TARGET_MODEL_VERSION,
            "wheel_sha256": _sha256(WHEEL_BYTES),
            "core_version": CORE_VERSION,
            **overrides,
        }

    def test__given_unknown_field__then_refuses(self):
        with pytest.raises(ValueError):
            self._record(note="unexpected")

    def test__given_matching_binding__then_no_problems(self):
        assert compatibility_record_problems(self._record(), **self._binding()) == []

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("manifest_sha256", "f" * 64),
            ("build", "another-build"),
            ("model_version", "2.181.0"),
            ("wheel_sha256", "f" * 64),
            ("core_version", "3.35.0"),
        ],
    )
    def test__given_other_binding__then_names_the_field(self, field, value):
        problems = compatibility_record_problems(
            self._record(), **self._binding(**{field: value})
        )

        assert len(problems) == 1
        assert problems[0].startswith(f"{field}:")

    def test__given_unknown_expected_value__then_it_is_a_problem(self):
        problems = compatibility_record_problems(
            self._record(), **self._binding(wheel_sha256=None)
        )

        assert len(problems) == 1
        assert problems[0].startswith("wheel_sha256:")

    def test__given_records__then_finds_the_matching_one(self):
        other = self._record(build="another-build")
        record = self._record()

        assert (
            matching_compatibility_record([other, record], **self._binding()) is record
        )
        assert matching_compatibility_record([other], **self._binding()) is None

    def test__given_records__then_round_trips_through_the_country_file(self, tmp_path):
        path = compatibility_records_path(tmp_path, "uk")
        record = self._record()

        write_compatibility_records(path, "uk", [record])

        assert path == tmp_path / "compatibility" / "uk.json"
        assert read_compatibility_records(path, "uk") == [record]
        assert json.loads(path.read_text())["country"] == "uk"

    def test__given_no_records__then_removes_the_country_file(self, tmp_path):
        path = compatibility_records_path(tmp_path, "uk")
        write_compatibility_records(path, "uk", [self._record()])

        write_compatibility_records(path, "uk", [])

        assert not path.exists()
        assert read_compatibility_records(path, "uk") == []

    def test__given_file_for_another_country__then_refuses(self, tmp_path):
        path = compatibility_records_path(tmp_path, "uk")
        write_compatibility_records(path, "uk", [self._record()])

        with pytest.raises(ValueError, match="us"):
            read_compatibility_records(path, "us")


class TestProbe:
    def test__given_lookup_replaced__then_model_constructor_gets_a_placeholder(
        self, monkeypatch
    ):
        from policyengine.tax_benefit_models.common import model_version

        # Restored when the test ends.
        monkeypatch.setattr(
            model_version,
            "certify_data_release_compatibility",
            model_version.certify_data_release_compatibility,
        )

        replace_certificate_lookup()
        certificate = model_version.certify_data_release_compatibility(
            "uk", runtime_model_version="2.180.0", runtime_data_build_fingerprint=None
        )

        assert certificate.compatibility_basis == CHECK_IN_PROGRESS_BASIS
        assert certificate.certified_for_model_version == "2.180.0"

    def test__given_output__then_weights_each_variable_by_its_entity(self):
        output = SimpleNamespace(
            data=SimpleNamespace(
                household=pd.DataFrame(
                    {
                        "household_net_income": [10.0, 20.0],
                        "household_weight": [2.0, 3.0],
                    }
                ),
                person=pd.DataFrame(
                    {"income_tax": [1.0, 4.0, 5.0], "person_weight": [1.0, 1.0, 2.0]}
                ),
            )
        )

        totals = weighted_totals(
            output, {"household_net_income": "household", "income_tax": "person"}
        )

        assert totals == {"household_net_income": 80.0, "income_tax": 15.0}

    def test__given_request__then_samples_simulates_and_reports(
        self, tmp_path, monkeypatch
    ):
        household_ids = [float(household_id) for household_id in range(1, 2501)]
        source = tmp_path / "source.h5"
        with pd.HDFStore(source, mode="w") as store:
            store["time_period"] = pd.Series([2024])
            store["household"] = pd.DataFrame({"household_id": household_ids})
            store["benunit"] = pd.DataFrame({"benunit_id": household_ids})
            store["person"] = pd.DataFrame(
                {
                    "person_id": household_ids,
                    "person_benunit_id": household_ids,
                    "person_household_id": household_ids,
                }
            )
        created = []
        loaded_household_ids = []
        simulated = []

        def create_datasets(datasets, years, data_folder, allow_unmanaged):
            created.append((datasets, years, data_folder, allow_unmanaged))
            household = pd.read_hdf(datasets[0], "household")
            loaded_household_ids.extend(household["household_id"])
            return {
                "source_2024": SimpleNamespace(
                    data=SimpleNamespace(household=household)
                )
            }

        model = SimpleNamespace(
            get_variable=lambda name: SimpleNamespace(
                entity="person" if name == "income_tax" else "household"
            )
        )

        def simulate(dataset_argument, model_argument, sample, variables_by_entity):
            simulated.append((dataset_argument, sample, variables_by_entity))
            return SimpleNamespace(
                data=SimpleNamespace(
                    household=pd.DataFrame(
                        {
                            "household_net_income": [1.0] * len(sample),
                            "household_weight": [2.0] * len(sample),
                        }
                    ),
                    person=pd.DataFrame({"income_tax": [3.0], "person_weight": [1.0]}),
                )
            )

        monkeypatch.setattr(
            compatibility_probe,
            "installed_version",
            lambda package: {
                "policyengine-uk": TARGET_MODEL_VERSION,
                "policyengine-core": CORE_VERSION,
                "policyengine": "6.20.5",
            }[package],
        )
        result = run_probe(
            {
                "country": "uk",
                "model_package": "policyengine-uk",
                "model_version": TARGET_MODEL_VERSION,
                "core_version": CORE_VERSION,
                "headline_variables": ["household_net_income", "income_tax"],
                "sample_size": SAMPLE_HOUSEHOLDS,
                "artifacts": {UK_DATASET: {"path": str(source), "year": 2024}},
                "data_folder": str(tmp_path / "datasets"),
                "result_path": str(tmp_path / "result.json"),
            },
            load_country=lambda country: (create_datasets, model),
            model_surface=lambda version, package: (["a", "b"], ["a"], {}),
            simulate=simulate,
        )

        sample = sample_household_ids(household_ids)
        data_folder = tmp_path / "datasets" / UK_DATASET
        assert created == [
            (
                [str(data_folder / "sample" / "source.h5")],
                [2024],
                str(data_folder),
                True,
            )
        ]
        assert loaded_household_ids == sample
        (simulated_call,) = simulated
        assert simulated_call[1] == sample
        assert simulated_call[2] == {
            "household": ["household_net_income"],
            "person": ["income_tax"],
        }
        assert result["model_version"] == TARGET_MODEL_VERSION
        assert result["core_version"] == CORE_VERSION
        assert result["policyengine_version"] == "6.20.5"
        assert result["variables"] == ["a", "b"]
        assert result["inputs"] == ["a"]
        assert result["input_aliases"] == {}
        assert result["artifacts"][UK_DATASET] == {
            "households": 2500,
            "sample_households": SAMPLE_HOUSEHOLDS,
            "sample_household_ids_sha256": household_ids_sha256(sample),
            "totals": {
                "household_net_income": 2.0 * SAMPLE_HOUSEHOLDS,
                "income_tax": 3.0,
            },
        }

    def test__given_us_file_in_core_layout__then_loads_it_whole(
        self, tmp_path, monkeypatch
    ):
        source = tmp_path / "source.h5"
        with h5py.File(source, "w") as file:
            file["person_id/2024"] = [1, 2, 3]
            file["household_id/2024"] = [10, 20, 30]
        created = []

        def create_datasets(datasets, years, data_folder, allow_unmanaged):
            created.extend(datasets)
            return {
                "source_2024": SimpleNamespace(
                    data=SimpleNamespace(
                        household=pd.DataFrame({"household_id": [10, 20, 30]})
                    )
                )
            }

        monkeypatch.setattr(
            compatibility_probe,
            "installed_version",
            lambda package: {
                "policyengine-us": "2.2.3",
                "policyengine-core": CORE_VERSION,
                "policyengine": "6.20.5",
            }[package],
        )
        result = run_probe(
            {
                "country": "us",
                "model_package": "policyengine-us",
                "model_version": "2.2.3",
                "core_version": CORE_VERSION,
                "headline_variables": [],
                "sample_size": 2,
                "artifacts": {"us_2024": {"path": str(source), "year": 2024}},
                "data_folder": str(tmp_path / "datasets"),
                "result_path": str(tmp_path / "result.json"),
            },
            load_country=lambda country: (create_datasets, None),
            model_surface=lambda version, package: ([], [], {}),
            simulate=lambda *args: None,
        )

        assert created == [str(source)]
        assert result["artifacts"]["us_2024"]["households"] == 3
        assert result["artifacts"]["us_2024"]["sample_households"] == 2

    def test__given_another_core_installed__then_refuses(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            compatibility_probe,
            "installed_version",
            lambda package: {
                "policyengine-uk": TARGET_MODEL_VERSION,
                "policyengine-core": "3.35.0",
                "policyengine": "6.20.5",
            }[package],
        )

        with pytest.raises(compatibility_probe.CompatibilityProbeError, match="3.35.0"):
            run_probe(
                {
                    "country": "uk",
                    "model_package": "policyengine-uk",
                    "model_version": TARGET_MODEL_VERSION,
                    "core_version": CORE_VERSION,
                    "headline_variables": [],
                    "sample_size": SAMPLE_HOUSEHOLDS,
                    "artifacts": {},
                    "data_folder": str(tmp_path),
                    "result_path": str(tmp_path / "result.json"),
                },
                load_country=lambda country: (None, None),
                model_surface=lambda version, package: ([], [], {}),
                simulate=lambda *args: None,
            )
