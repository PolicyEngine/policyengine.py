"""Check one Microcosm data build against one model version.

``scripts/bundle.py check-compatibility`` runs this for one build, UK or US.
The check passes only when all of these hold:

1. The build's manifest passes the metadata checks ``certify-data`` makes
   before it downloads anything: the tagged-layout check, a recorded build
   model and core, and a SHA-256 for every microdata H5 file.
2. Each H5 file, downloaded and verified against the manifest's SHA-256,
   stores no column its build model defines and the new model does not.
   The build model is read in a throwaway ``uv run`` environment as the
   regional input audit reads it (``regional_input_surface``); the new model
   in the probe's environment.
3. Each file loads through .py under exactly the new model wheel (verified
   against PyPI's SHA-256) and core: whole, or a part at a time when it is
   too large for that (``compatibility_parts``).
4. A 2,000-household sample of each file, drawn as
   ``compatibility_probe.sample_household_ids`` describes, runs under that
   model and core, and every headline variable has a finite, positive
   weighted total.

A pass returns a ``CompatibilityRecord``, which ``certify-data
--compatibility-record`` turns into a certificate on the basis
``compatibility_checked_exact_pair``.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple, Optional

import requests

from policyengine.provenance.certification import (
    COUNTRY_MODEL_PACKAGES,
    CertificationError,
    default_bundle_source_path,
    fetch_release_manifest,
    require_tagged_layout,
)
from policyengine.provenance.compatibility_probe import (
    SAMPLE_HOUSEHOLDS,
    SAMPLE_METHOD,
    SAMPLE_SALT,
)
from policyengine.provenance.compatibility_record import (
    SHA256_PATTERN,
    CompatibilityArtifactCheck,
    CompatibilityModelPackage,
    CompatibilityRecord,
    CompatibilitySample,
)
from policyengine.provenance.manifest import (
    HF_REQUEST_TIMEOUT_SECONDS,
    DataReleaseArtifact,
    RegionalInputArtifactEvidence,
    fetch_pypi_wheel_metadata,
    https_dataset_uri,
    release_build_id,
)
from policyengine.provenance.regional_input_surface import (
    BUILD_MODEL_INDEX,
    BUILD_MODEL_KEPT_UV_SETTINGS,
    BUILD_MODEL_PYTHON,
    RegionalInputSurfaceError,
    _build_model_surface,
    _sha256_file,
    _stored_columns,
    compare_input_surface,
    regional_build_cutoff,
)

#: The variables whose sample totals must be finite and positive.
HEADLINE_VARIABLES: dict[str, tuple[str, ...]] = {
    "uk": (
        "household_net_income",
        "income_tax",
        "universal_credit",
        "child_benefit",
        "state_pension",
        "pension_credit",
        "housing_benefit",
    ),
    "us": (
        "household_net_income",
        "income_tax",
        "snap",
        "ssi",
        "social_security",
    ),
}
PROBE_MODULE = "policyengine.provenance.compatibility_probe"
#: The checkout this module was imported from, which the probe installs.
REPO_ROOT = Path(__file__).resolve().parents[3]
DOWNLOAD_CHUNK_BYTES = 1024 * 1024

Download = Callable[[str, Path, dict[str, str]], None]


class CompatibilityCheckError(ValueError):
    """The build does not pass the check against the model version."""


class PinnedArtifact(NamedTuple):
    """A microdata file of the build with the revision and SHA-256 it is
    pinned to."""

    artifact: DataReleaseArtifact
    revision: str
    sha256: str


def total_problems(totals: dict[str, Any], variables: Iterable[str]) -> list[str]:
    """Describe each headline total that is missing, not finite or not positive."""
    problems = []
    for variable in variables:
        if variable not in totals:
            problems.append(f"{variable}: no total")
            continue
        value = totals[variable]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            problems.append(f"{variable}: {value!r} is not finite")
        elif value <= 0:
            problems.append(f"{variable}: {value} is not positive")
    return problems


def probe_command(
    *,
    policyengine_source: Path,
    wheel_path: Path,
    core_version: str,
    extra_requirements: Iterable[str],
    request_path: Path,
) -> list[str]:
    """Run the probe with exactly this .py checkout, model wheel and core.

    As for the build model, ``--isolated --no-project --no-config`` gives a
    fresh environment that ignores the caller's project and uv settings, and
    PyPI is the only index. The checkout is installed editable, so the probe
    imports the checkout's current source; uv caches a wheel it builds from
    a plain directory and could reuse it after the source changes.
    """
    extras = [
        argument
        for requirement in extra_requirements
        for argument in ("--with", requirement)
    ]
    return [
        "uv",
        "run",
        "--isolated",
        "--no-project",
        "--no-config",
        "--default-index",
        BUILD_MODEL_INDEX,
        "--python",
        BUILD_MODEL_PYTHON,
        "--with-editable",
        str(policyengine_source),
        "--with",
        str(wheel_path),
        "--with",
        f"policyengine-core=={core_version}",
        *extras,
        "python",
        "-I",
        "-m",
        PROBE_MODULE,
        str(request_path),
    ]


def probe_environment(environ: Optional[dict[str, str]] = None) -> dict[str, str]:
    """The probe's environment: no tokens, no .py settings, no uv overrides.

    The probe reads only local files, so Hugging Face tokens are removed.
    ``POLICYENGINE_*`` settings are removed so the caller's configuration
    cannot steer the run, and ``POLICYENGINE_SKIP_COUNTRY_IMPORTS`` is set
    so importing .py builds no model before the certificate lookup is
    replaced.
    """
    source = os.environ if environ is None else environ
    environment = {
        key: value
        for key, value in source.items()
        if key != "VIRTUAL_ENV"
        and not key.startswith(("HF_", "HUGGING", "POLICYENGINE_"))
        and (not key.startswith("UV_") or key in BUILD_MODEL_KEPT_UV_SETTINGS)
    }
    environment["POLICYENGINE_SKIP_COUNTRY_IMPORTS"] = "1"
    return environment


def download_file(url: str, destination: Path, headers: dict[str, str]) -> None:
    """Stream ``url`` to ``destination``, replacing it only when complete."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f"{destination.name}.partial")
    try:
        with requests.get(
            url, headers=headers, stream=True, timeout=HF_REQUEST_TIMEOUT_SECONDS
        ) as response:
            if response.status_code != 200:
                raise CompatibilityCheckError(
                    f"Could not download {url} ({response.status_code})."
                )
            with partial.open("wb") as file:
                for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                    file.write(chunk)
    except requests.RequestException as exc:
        raise CompatibilityCheckError(f"Could not download {url}.") from exc
    partial.replace(destination)


def _download_verified(
    download: Download,
    url: str,
    destination: Path,
    headers: dict[str, str],
    expected_sha256: str,
    label: str,
) -> None:
    """Download unless a verified copy is already there; refuse other bytes."""
    if destination.is_file() and _sha256_file(destination) == expected_sha256:
        return
    download(url, destination, headers)
    actual = _sha256_file(destination)
    if actual != expected_sha256:
        raise CompatibilityCheckError(
            f"{label}: the downloaded bytes have SHA-256 {actual}, not "
            f"{expected_sha256}."
        )


def _microdata_artifacts(
    artifacts: dict[str, DataReleaseArtifact],
) -> dict[str, PinnedArtifact]:
    """The build's microdata H5 files; each must name a revision and SHA-256."""
    microdata = {
        name: artifact
        for name, artifact in sorted(artifacts.items())
        if artifact.kind == "microdata" and Path(artifact.path).suffix.lower() == ".h5"
    }
    if not microdata:
        raise CompatibilityCheckError("The build lists no microdata H5 file.")
    unpinned = sorted(
        name
        for name, artifact in microdata.items()
        if not artifact.sha256 or not artifact.revision
    )
    if unpinned:
        raise CompatibilityCheckError(
            f"Microdata files {unpinned} have no sha256 or revision in the "
            "manifest, so their bytes cannot be verified."
        )
    return {
        name: PinnedArtifact(artifact, artifact.revision or "", artifact.sha256 or "")
        for name, artifact in microdata.items()
    }


def _run_probe(
    run: Callable[..., Any], command: list[str], label: str, result_path: Path
) -> dict[str, Any]:
    try:
        # Its output, the progress of a file loaded in parts, is shown as it runs.
        run(
            command,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
            env=probe_environment(),
        )
    except subprocess.CalledProcessError as exc:
        detail = " | ".join((exc.stderr or "").strip().splitlines()[-5:])
        raise CompatibilityCheckError(
            f"The sample run under {label} failed: {detail or exc}"
        ) from exc
    except OSError as exc:
        raise CompatibilityCheckError(
            f"Cannot run uv for the sample run under {label}."
        ) from exc
    try:
        result = json.loads(result_path.read_text())
    except (OSError, ValueError) as exc:
        raise CompatibilityCheckError(
            f"The sample run under {label} wrote no result."
        ) from exc
    if not isinstance(result, dict):
        raise CompatibilityCheckError(f"The sample run under {label} wrote no result.")
    return result


def check_build_compatibility(
    *,
    country: str,
    manifest_uri: str,
    model_version: str,
    work_dir: Path,
    core_version: Optional[str] = None,
    token: Optional[str] = None,
    policyengine_source: Optional[Path] = None,
    bundle_path: Optional[Path] = None,
    run: Optional[Callable[..., Any]] = None,
    download: Optional[Download] = None,
    now: Optional[datetime] = None,
) -> CompatibilityRecord:
    """Check one build against one model version; return the record of a pass.

    ``core_version`` defaults to the bundle's policyengine-core pin. Files go
    under ``work_dir``; a file already there with the manifest's SHA-256 is
    not downloaded again. ``run`` (``subprocess.run``) runs uv and
    ``download`` (``download_file``) fetches the wheel and H5 files.
    Raises ``CompatibilityCheckError`` with the reason when the build does
    not pass.
    """
    if country not in COUNTRY_MODEL_PACKAGES:
        raise CompatibilityCheckError(f"Unknown country {country!r}.")
    model_package = COUNTRY_MODEL_PACKAGES[country]  # type: ignore[index]
    run = run if run is not None else subprocess.run
    download = download if download is not None else download_file
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    policyengine_source = Path(policyengine_source or REPO_ROOT)
    bundle = json.loads(Path(bundle_path or default_bundle_source_path()).read_text())
    packages = bundle.get("packages") or {}

    # 1. Metadata, before any download.
    try:
        manifest, manifest_sha256, parts = fetch_release_manifest(
            manifest_uri, token=token
        )
        require_tagged_layout(manifest, parts, token)
    except CertificationError as exc:
        raise CompatibilityCheckError(str(exc)) from exc
    build = manifest.build
    build_model = build.built_with_model_package if build is not None else None
    build_core = build.built_with_core_package if build is not None else None
    if build is None or build_model is None or build_core is None:
        raise CompatibilityCheckError(
            "The build's manifest records no build model and core "
            "(built_with_model_package and built_with_core_package), so there "
            "is nothing to compare the new model with."
        )
    if build_model.name != model_package:
        raise CompatibilityCheckError(
            f"The build was built with {build_model.name}, not {model_package}."
        )
    core_version = core_version or (packages.get("policyengine-core") or {}).get(
        "version"
    )
    if not core_version:
        raise CompatibilityCheckError(
            "No policyengine-core version: pass --core-version or pin the core "
            "in the bundle."
        )
    # The build's own model on another core is checked like a new model: the
    # sample run under that core is the check, and the column comparison of
    # the model with itself finds nothing dropped.
    if (build_model.version, build_core.version) == (model_version, core_version):
        raise CompatibilityCheckError(
            f"The build was built with {model_package} {model_version} and "
            f"policyengine-core {core_version}; it is certified on that basis "
            "and needs no compatibility check."
        )
    build_id = release_build_id(build)
    if not build_id:
        raise CompatibilityCheckError("The build's manifest names no build.")
    microdata = _microdata_artifacts(manifest.artifacts)
    extra_requirements = []
    spm_version = (packages.get("spm-calculator") or {}).get("version")
    if country == "us" and spm_version:
        extra_requirements.append(f"spm-calculator=={spm_version}")
    label = f"{model_package} {model_version} with policyengine-core {core_version}"

    # 2. The exact model wheel, as PyPI lists it.
    wheel = fetch_pypi_wheel_metadata(model_package, model_version)
    wheel_sha256, wheel_url = wheel.get("sha256"), wheel.get("url")
    if not wheel_sha256 or not wheel_url or not wheel_url.endswith(".whl"):
        raise CompatibilityCheckError(
            f"PyPI lists no wheel for {model_package} {model_version}."
        )
    wheel_path = work_dir / "wheels" / wheel_url.rsplit("/", 1)[1]
    _download_verified(
        download,
        wheel_url,
        wheel_path,
        {},
        wheel_sha256,
        f"The {model_package} {model_version} wheel",
    )

    # 3. Each H5 file, verified against the manifest.
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    files: dict[str, Path] = {}
    for name, (artifact, revision, sha256) in microdata.items():
        url = https_dataset_uri(
            artifact.repo_id,
            artifact.path,
            revision,
            repo_type=artifact.repo_type or parts["repo_type"],
        )
        destination = work_dir / "data" / name / Path(artifact.path).name
        _download_verified(download, url, destination, headers, sha256, name)
        files[name] = destination

    # 4. The columns each file stores, and the build model's variables.
    evidence: dict[str, RegionalInputArtifactEvidence] = {}
    years: dict[str, int] = {}
    for name, path in files.items():
        artifact, revision, sha256 = microdata[name]
        try:
            periods = _stored_columns(path, model_package)
        except RegionalInputSurfaceError as exc:
            raise CompatibilityCheckError(f"{name}: {exc}") from exc
        evidence[name] = RegionalInputArtifactEvidence(
            repo_id=artifact.repo_id,
            repo_type=artifact.repo_type or parts["repo_type"],
            path=artifact.path,
            revision=revision,
            sha256=sha256,
            columns=sorted(
                {column for columns in periods.values() for column in columns}
            ),
            columns_by_period=periods,
        )
        years[name] = int(min(periods))
    # A build that records no ``built_at`` is read without ``--exclude-newer``,
    # so the build model's dependencies resolve to their newest compatible
    # releases rather than those available when the build was made.
    try:
        build_variables, build_inputs = _build_model_surface(
            build_model.version,
            build_core.version,
            run=run,
            exclude_newer=regional_build_cutoff(manifest) if build.built_at else None,
            model_package=model_package,
        )
    except RegionalInputSurfaceError as exc:
        raise CompatibilityCheckError(str(exc)) from exc

    # 5. The sample run under the new model.
    request_path = work_dir / "probe_request.json"
    result_path = work_dir / "probe_result.json"
    result_path.unlink(missing_ok=True)
    headline = list(HEADLINE_VARIABLES[country])
    request_path.write_text(
        json.dumps(
            {
                "country": country,
                "model_package": model_package,
                "model_version": model_version,
                "core_version": core_version,
                "headline_variables": headline,
                "sample_size": SAMPLE_HOUSEHOLDS,
                "artifacts": {
                    name: {"path": str(path), "year": years[name]}
                    for name, path in files.items()
                },
                "data_folder": str(work_dir / "datasets"),
                "result_path": str(result_path),
            },
            indent=2,
        )
    )
    result = _run_probe(
        run,
        probe_command(
            policyengine_source=policyengine_source,
            wheel_path=wheel_path,
            core_version=core_version,
            extra_requirements=extra_requirements,
            request_path=request_path,
        ),
        label,
        result_path,
    )
    resolved = (result.get("model_version"), result.get("core_version"))
    if resolved != (model_version, core_version):
        raise CompatibilityCheckError(
            f"The sample run used {model_package} {resolved[0]} with "
            f"policyengine-core {resolved[1]}, not {label}."
        )

    # 6. Columns the new model would not read.
    variables = result.get("variables")
    inputs = result.get("inputs")
    aliases = result.get("input_aliases") or {}
    if (
        not isinstance(variables, list)
        or not isinstance(inputs, list)
        or not isinstance(aliases, dict)
    ):
        raise CompatibilityCheckError(
            f"The sample run under {label} reported no variable lists."
        )
    try:
        comparison = compare_input_surface(
            evidence,
            variables,
            inputs,
            aliases,
            build_model_variables=build_variables,
            build_model_inputs=build_inputs,
            model_package=model_package,
        )
    except RegionalInputSurfaceError as exc:
        raise CompatibilityCheckError(str(exc)) from exc
    if comparison["dropped_columns"]:
        raise CompatibilityCheckError(
            f"The build stores columns {model_package} {build_model.version} "
            f"defines and {model_version} does not, so {model_version} would "
            f"not read them: {comparison['dropped_columns']}."
        )

    # 7. The sample and its totals.
    policyengine_version = result.get("policyengine_version")
    if not isinstance(policyengine_version, str) or not policyengine_version:
        raise CompatibilityCheckError(
            f"The sample run under {label} reported no policyengine_version."
        )
    reported = result.get("artifacts")
    if not isinstance(reported, dict) or set(reported) != set(files):
        raise CompatibilityCheckError(
            f"The sample run under {label} reported files "
            f"{sorted(reported or {})}, not {sorted(files)}."
        )
    problems: list[str] = []
    checks: dict[str, CompatibilityArtifactCheck] = {}
    for name, path in files.items():
        entry = reported[name]
        if not isinstance(entry, dict):
            problems.append(f"{name}: the run reported {entry!r}, not a mapping")
            continue
        households = entry.get("households")
        sample_households = entry.get("sample_households")
        expected_sample = (
            min(SAMPLE_HOUSEHOLDS, households)
            if isinstance(households, int) and households > 0
            else None
        )
        if (
            not isinstance(households, int)
            or expected_sample is None
            or sample_households != expected_sample
        ):
            problems.append(
                f"{name}: the sample holds {sample_households} of {households} "
                f"households, not {expected_sample}"
            )
            continue
        totals = entry.get("totals")
        if not isinstance(totals, dict):
            totals = {}
        sample_digest = entry.get("sample_household_ids_sha256")
        if not isinstance(sample_digest, str) or not re.fullmatch(
            SHA256_PATTERN, sample_digest
        ):
            problems.append(
                f"{name}: sample_household_ids_sha256 is {sample_digest!r}, "
                "not a SHA-256"
            )
            continue
        artifact_problems = total_problems(totals, headline)
        if artifact_problems:
            problems.extend(f"{name}: {problem}" for problem in artifact_problems)
            continue
        artifact, revision, sha256 = microdata[name]
        checks[name] = CompatibilityArtifactCheck(
            path=artifact.path,
            revision=revision,
            sha256=sha256,
            year=years[name],
            households=households,
            sample_households=expected_sample,
            sample_household_ids_sha256=sample_digest,
            totals={variable: float(totals[variable]) for variable in headline},
        )
    if problems:
        raise CompatibilityCheckError(
            f"The sample run under {label} did not pass: {'; '.join(problems)}."
        )

    return CompatibilityRecord(
        country=country,  # type: ignore[arg-type]
        manifest_uri=manifest_uri,
        manifest_sha256=manifest_sha256,
        release=manifest.release,
        build=build_id,
        built_with_model_version=build_model.version,
        built_with_core_version=build_core.version,
        model_package=CompatibilityModelPackage(
            name=model_package,
            version=model_version,
            wheel_sha256=wheel_sha256,
            wheel_url=wheel_url,
        ),
        core_version=core_version,
        policyengine_version=policyengine_version,
        sample=CompatibilitySample(
            method=SAMPLE_METHOD, salt=SAMPLE_SALT, size=SAMPLE_HOUSEHOLDS
        ),
        headline_variables=headline,
        artifacts=checks,
        never_modelled_columns=comparison["never_modelled_columns"],
        defaulted_inputs=comparison["defaulted_inputs"],
        checked_at=(now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
