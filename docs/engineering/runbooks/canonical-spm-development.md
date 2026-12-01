# Canonical SPM wrapper development and remaining release gates

This runbook records the historical SPM development procedure. The checked-in
6.20.2 bundle pins US 2.2.2, Core 3.34.10, UK 2.177.7 and spm-calculator 1.1.0.
The US certificate covers `populace-us-2024-spm-20260915`. The `ce_trend` county
forecast for vintage 2020 has SHA-256
`335e6755dc8e0bd883e09b76c2bd53a5315683773e44d50085c7d6b8832b6291`.

The configuration accepts exactly `forecast_content_sha256`, `scenario`,
`geography_kind`, `geography_id`, `county_vintage` and `as_of`. The hash and
scenario are mandatory in a bundle. County and national modes omit
`geography_id`; metro requires it. `as_of`, when present, is an ISO calendar
date. Unknown fields, paths, provider overrides and fallback settings fail
validation. Country runtime validation resolves scenario, year and location
against the pinned artifact when the calculation needs SPM.

## Historical local development fixture

Use a fresh isolated environment containing the exact qualified local country,
calculator and Core wheels. Preserve all earlier qualification environments. Set
`SPM_PYTHON` to that environment's interpreter and `SPM_COUNTRY_WHEEL` and
`SPM_CALCULATOR_WHEEL` to the authenticated wheel paths. The following command
reads wheel `METADATA` and hashes the bytes; it never substitutes an invented
registry release or changes the packaged manifest.

```bash
UV_CACHE_DIR=/tmp/wrapper-spm-uv-cache \
  uv run --python "$SPM_PYTHON" --no-sync python scripts/bundle.py \
  development-manifest \
  --country-wheel "$SPM_COUNTRY_WHEEL" \
  --calculator-wheel "$SPM_CALCULATOR_WHEEL" \
  --output /tmp/wrapper-spm-development-manifest.json
```

### Historical wheel inventory

The development worker recorded country wheel version 1.824.7 with SHA-256
`7644819916a4f8ca2aa37a4a9d992fa834bfa66ab2d441326a9686baa5c1a688`.
The worker recorded calculator wheel version 1.0.0 with SHA-256
`c49c41da5fd482e563eaea956e205a3ba6841cadd4dd32bef4c0c3dbce17ffba`.
The calculator wheel uses the canonical source commit
`fd7de4b3b670a10acd72567904ccea800252c9a5`. The worker used Core 3.30.1 and UK
2.90.2.

The fixture records `development.data_certification: not_certified` and
`development.promotion_status: pending`. It removes the inherited US
`certification` and `certified_data_artifact`; inherited data metadata is
reference-only. It records the real local wheel names, versions, file URIs and
SHA-256 hashes. UK release metadata is retained unchanged. It refuses to
overwrite the packaged manifest.

US initialisation defers data certification until code requests certification
or uses bundled data. UK initialisation continues to require a compatibility
receipt. An explicitly enabled pytest plugin supplies the
`unverified_development_fixture` receipt when those US entrypoints request
certification and disables remote data-manifest fetches for that test process.
It does not add a compatibility claim, certify a dataset, or install a production
environment-variable override. Its existing receipt field
`certified_for_model_version` names the tested runtime; the
`unverified_development_fixture` basis explicitly denies certification.

```bash
UV_CACHE_DIR=/tmp/wrapper-spm-uv-cache \
  uv run --python "$SPM_PYTHON" --no-sync python -m pytest \
  -p tests.fixtures.spm_development \
  --spm-development-manifest /tmp/wrapper-spm-development-manifest.json \
  tests/test_spm_selection.py tests/test_spm_model.py \
  tests/test_spm_household.py -q
```

The plugin requires explicit opt-in and checks installed US/Core/calculator
versions, both local wheel hashes, and every installed country/calculator
package file against those wheel bytes before country imports. It authenticates
the actual US/Core/calculator import origins and package search paths, rejects
shadowing from `PYTHONPATH` or previously loaded modules, and repeats these
checks after bootstrap. Core wheel bytes are checked by the separate four-wheel
native probe. Only focused household
and synthetic small-dataset tests belong in this command. The final acceptance
worker owns the heavy population process. Local enriched H5 experiments use an
explicit path with `allow_unmanaged=True` and record unverified local provenance.

An explicitly labelled development script can use the same bootstrap before
importing country models. This helper lives under `tests/fixtures` and is not a
production environment override:

```python
from tests.fixtures.spm_development import activate_spm_development_manifest

development = activate_spm_development_manifest(
    "/tmp/wrapper-spm-development-manifest.json"
)
import policyengine as pe

assert development["development"]["promotion_status"] == "pending"
certification = pe.us.model.require_data_certification()
assert certification.compatibility_basis == "unverified_development_fixture"
```

Run such a script from the wrapper worktree with the isolated interpreter and
`uv run --python "$SPM_PYTHON" --no-sync`. The final acceptance worker can
then call `pe.us.managed_microsimulation(dataset=LOCAL_H5,
allow_unmanaged=True, spm={...})`. That local-data call records
`compatibility_basis="unverified_explicit_local_unmanaged"` and
`certified_by=None`. The test plugin supplies a separate unverified fixture
receipt. Only that worker is authorised for the heavy population process.

Bundle-only tests avoid the country bootstrap entirely:

```bash
UV_CACHE_DIR=/tmp/wrapper-spm-uv-cache POLICYENGINE_SKIP_COUNTRY_IMPORTS=1 \
  uv run --python "$SPM_PYTHON" --no-sync python -m pytest --noconftest \
  tests/test_spm_bundle_tooling.py tests/test_bundle_metadata.py \
  tests/test_bundle.py -q
```

## Stage and verify published measurement pins

The operator command validates all settings before writing. Omitting
`--calculator-version` stages only configuration and preserves package pins
and data certification. This example shows the historical staging command:

```bash
uv run --python "$SPM_PYTHON" --no-sync python scripts/bundle.py set-spm \
  --forecast-content-sha256 3d86d5c4c0423480e6b69b75d222ffa4a7a2639e4094df5ba2504af01be17173 \
  --scenario ce_trend
uv run --python "$SPM_PYTHON" --no-sync python scripts/bundle.py check
```

After the calculator's actual registry release is authorised and published,
repeat `set-spm` with `--calculator-version "$PUBLISHED_CALCULATOR_VERSION"`.
The command fetches that exact version's authoritative PyPI metadata, requires
one non-yanked universal wheel on `files.pythonhosted.org`, downloads its bytes,
and checks the registry SHA-256 before writing. It adds `spm-calculator` as a
hashed `runtime_dependency` scoped to the US, adds it to US/models/dev extras,
and preserves UK requirements. The version must come from the real release;
local wheel metadata is not proof of registry publication.

Both `bundle.py check` and `bundle.py check --published-spm` pass on the
checked-in bundle. The published check verifies the measurement pin and
calculator dependency metadata and rejects development fixtures.

## Historical pre-promotion checklist

1. Complete the coordinator's canonical numerical acceptance and source/review
   gates. Deploy the separately owned protections for old bundle images before
   calculator publication. Record the reviewed source and actual published
   calculator wheel identity and import/content verification.
2. Authenticate the producer's clean reviewed source and build a new immutable
   native source-enrichment release. The completed producer handoff records a
   local candidate at `/private/tmp/microcosm-spm-native-role-final-20260909`,
   whose H5 SHA-256 is
   `6496cc4393d4d3c6574f76eca231de5898c803b9067645591fd5c4d3e65aee84`.
   The candidate is not published or certified. The new person primitive is
   `is_spm_independent_minor_role`; all prior fields, values, dtypes, membership,
   county inputs and weights are preserved. This is source enrichment, not
   recalibration. The inherited diagnostics remain schema 5, SHA-256
   `870449b44e86b13b25bcea1a57f0e7af37f4d4db18be815eea3acdf9fe6eb40e`;
   relabelling those diagnostics as schema 6 is invalid.
3. In the producer checkout, run its real `python -m
   microcosm.data.source_enrichment --certify` contract with the new candidate,
   exact parent H5 and actual country/Core/wrapper compatibility wheels. That
   contract verifies native loaders, registration, input precedence and wheel
   source identities without a full population simulation. Run the actual
   publisher's `--preflight-only` contract. The producer handoff contains the
   full commands. Commit authentication and compatibility evidence are still
   required; no edited compatibility ranges can replace them.
4. Publish the reviewed immutable enrichment release only after its real gates
   pass. Resolve the actual country/wrapper publication sequence with the
   coordinator; do not invent future versions to break that dependency.
   Refresh country and wrapper locks against real registry bytes.
5. Certify the published data release through `scripts/bundle.py certify-data
   --country us --data-producer populace --model-version
   "$PUBLISHED_COUNTRY_VERSION" --manifest-uri "$PUBLISHED_RELEASE_MANIFEST_URI"`.
   The URI must identify the actual immutable producer release. This command
   updates the country pin and data metadata from real compatibility evidence.
   Regenerate bundle artifacts and TRACE sidecars, inspect full-manifest hash
   bindings, and run the required exact model/data tests. Staging an SPM hash
   changes the manifest bytes; old sidecar bindings cannot establish provenance
   for those new bytes.
6. Finish the coordinator-owned final population, simulation beta, API staging,
   browser/client and production version-route acceptance. The focused local
   tests above do not establish those deployment gates.

No release, publication, deployment, full population run or data certification
was performed by this wrapper tooling work.

Both vendored TRACE sidecars bind the checked-in manifest SHA-256
`07da3cc8567ce06d61b1dddbcb038e484865231827d6ec4bd0d40046aed96e3b`.
