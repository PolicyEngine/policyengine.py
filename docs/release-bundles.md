# Release Bundles

> **Current process.** Certification runs inside this repository:
> `scripts/bundle.py certify-build` checks a US or UK Microcosm build against
> a model version and certifies it, deriving the vendored country manifest
> directly from the build's release manifest (see the
> [data certification](engineering/skills/data-certification.md)
> engineering skill and the
> [Microcosm certification runbook](engineering/runbooks/microcosm-certification.md)).
> The intermediate `policyengine-bundles` repository flow is retired; its
> published bundles remain the historical record of earlier certifications.
> The architecture below — the data producer publishes immutable build
> manifests, `policyengine.py` certifies — is unchanged.

This document defines the intended reproducibility boundary for `policyengine.py`.

## Preparing and checking release artifacts

After certifying a new country/data pair, prepare its complete sidecars with
`python scripts/bundle.py generate --include-tros`. Review the generated manifest,
TRO source hashes and locations, and the resolved `uv.lock` together. Ordinary
local generation can emit limited provenance when a remote manifest is unavailable;
that output cannot pass the public release checks.

Trusted same-repository PRs, Versioning, and Publish require:

```bash
python scripts/check_release_credentials.py
python scripts/bundle.py check --published-spm --include-tros --strict-tros
python scripts/release_lock.py
```

Strict generation requires full US/UK release manifests from pinned revisions,
matching the raw hashes and URLs in the reviewed sidecars. It checks the existing
publisher compatibility contract and certified dataset hash, and requires pinned
model wheel hashes and URLs. The certified model must match the corresponding
runtime package name/version, any explicit component wheel pins, and the exact
wheel URL and SHA256 in the reviewed `uv.lock`. Missing credentials, fetch failures, missing datasets,
or changed source bytes stop the workflow. These metadata checks do not replace
native dataset certification or the model test suite. Supply a read-only Hugging
Face credential through the repository's `HUGGING_FACE_TOKEN` secret; PR verification
uses `pull_request` only for same-repository heads, never `pull_request_target`.
Each trusted verification job authenticates its actual credential with Hugging
Face's `whoami-v2` endpoint and requires access-token role `read`. Missing metadata,
write scope, and unrecognized or fine-grained permission schemas fail closed;
the check logs no token, account details, or response body. The workflow does not
change existing credential permissions.

Versioning checks those reviewed inputs before the bump, generates the versioned
bundle metadata, and runs `python scripts/release_lock.py --refresh`. The helper
clears inherited uv resolver overrides, explicitly disables frozen mode, resolves
from PyPI without local sources, and permits only the root package version to change
in the reviewed lock. Every locked distribution must use an HTTPS artifact URL
on PyPI's `files.pythonhosted.org` host and a valid SHA256 digest; a registry source
label alone is insufficient. Any dependency graph change fails and restores the original
lock; stage such changes in a reviewed PR instead. Every workflow pins the uv release in its
`setup-uv` step: the lock's dependency-marker spelling depends on the resolver
version, so an unpinned latest uv can rewrite reviewed edges and fail this check.
Raise that pin and regenerate `uv.lock` with the same uv in one reviewed PR. The helper then runs the actual
`uv lock --check`. Final unpublished dependency pins must wait for registry
publication before these checks can pass.

The bump changes the wrapper version, bundle identifiers, derived requirements and
citation fields, root lock version, and the TRO bundle-manifest hash/composition
fingerprint and wrapper-version fields. Remote data and model hashes, certification
fields, dataset identities, and fixed repository emission context remain unchanged.
TRO timestamps come from the pinned manifest, not the current clock. The changelog
uses Towncrier's release date and consumes the reviewed fragments. Run the actual
version helper, generator, strict checks, and lock refresh in a staging checkout
before merge, and compare the eventual published wheel against that receipt.

The key design decision is:

- the data producer (Microcosm) builds and publishes immutable data artifacts
- `policyengine.py` is the only component that certifies supported runtime bundles
- `policyengine.py` does not rebuild country data itself

This keeps country-specific data construction in the data producer while still giving users a single top-level version to cite and pin.

## Installing a certified bundle

Use pip for ordinary library installs:

```bash
pip install policyengine
```

Use the bundle installer when you want the certified package scaffold and the
certified datasets for a cited `policyengine` version:

```bash
uvx --from policyengine==4.19.1 policyengine bundle install 4.19.1
```

When run from `uvx` or `pipx`, the command creates or reuses `.venv`. Inside an
existing virtualenv or conda environment, it installs into that active
environment. It installs the bundled Python packages with pip, downloads the
certified default US and UK datasets into `./data`, and writes a
`./data/.policyengine-bundle-receipt.json` receipt that records the target
Python.
An existing file is reused when its SHA-256 matches the manifest. Otherwise, a
verified download atomically replaces it.

The command invokes the same bundle materializer used by calculations. The
materializer uses the manifest's exact Hugging Face repository type, immutable
revision, and certified SHA-256. The data package name is retained only as
provenance metadata; it does not select a download implementation.

Regional datasets may also be certified in the bundle manifest. They are not
eagerly downloaded by `policyengine bundle install`; callers should materialize
the certified regional URI from the manifest when they run a regional
simulation.

Useful variants:

```bash
uvx --from policyengine policyengine bundle install
uvx --from policyengine policyengine bundle install --country uk
uvx --from policyengine policyengine bundle install --no-datasets
uvx --from policyengine policyengine bundle install --no-packages --yes
uvx --from policyengine policyengine bundle install --yes
```

Use `--no-packages` when packages are installed from a separate lockfile. The
command still downloads and verifies the selected certified datasets and writes
the bundle receipt, but it does not resolve Python, create a virtual environment,
or install packages. Dataset-only receipts omit `target_python`; `bundle status`
therefore inspects its current interpreter unless `--python` or `--venv` is
supplied explicitly.

Check a local environment against a bundle:

```bash
uvx --from policyengine policyengine bundle status --data-dir ./data
uvx --from policyengine policyengine bundle verify 4.19.1 --data-dir ./data
policyengine bundle manifest 4.19.1
```

`status` and `verify` use the receipt's recorded target Python by default. Pass
`--venv` or `--python` only to inspect a different environment explicitly.

## Why this boundary exists

For countries like the UK, the data package is not model-independent. Dataset construction, imputations, and calibration steps call the country model directly. That means a published dataset artifact depends on:

- the country model version used during data construction
- the calibration targets used during data construction
- the raw input data used during data construction

If `policyengine.py` only pins a country model version and a data package version without checking that relationship, the provenance boundary is incomplete.

## Roles

### Country model package

Examples: `policyengine-uk`, `policyengine-us`

The country model package owns:

- policy logic
- variables and parameters
- reforms

It does not own final runtime bundle certification.

### Country data package

Example: `microcosm-data`, Microcosm's data package, which publishes US
builds to `policyengine/populace-us` and UK builds to
`policyengine/populace-uk-private`.

The country data package owns:

- data build pipelines
- raw input acquisition
- calibration target snapshots
- expensive dataset construction
- publishing each build, with its provenance, in its own immutable folder,
  `releases/<release>/<build>/`, listed in the repository's `releases.json`

It does not define the final supported runtime bundle exposed to users.

### `policyengine.py`

`policyengine.py` owns:

- runtime bundle certification
- user-facing reproducibility boundaries
- the supported mapping from `policyengine.py` version to country model version and certified data artifact

It does not rebuild microdata artifacts.

Certification runs in this repository:
`src/policyengine/data/bundle/manifest.json` carries the certified
`data_releases.{country}` entry derived directly from the country's published
build manifest. The same command certifies a Microcosm build of either
country, named by release and build:

```bash
python scripts/bundle.py certify-build --country us \
  --national-build <national build> \
  --local-area-build <local-area build> \
  --model-version "<policyengine-us-version>"
```

It runs the [compatibility check](#compatibility-rule) on each build not made
with that model version, then
`certify-data` with each build's own folder at the commit that published it:

```bash
python scripts/bundle.py certify-data --country us --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-national/<build>/release_manifest.json" \
  --regional-manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-local/<build>/release_manifest.json" \
  --model-version "<policyengine-us-version>"
```

That produces one US bundle manifest entry containing the Microcosm national
default dataset and the certified ACS-local regional dataset. State and
congressional-district simulations use the latter with runtime row filters, so
derived `states/*.h5` or `districts/*.h5` files are not vendored into
`data_releases.us.datasets`. The UK is certified the same way, from
`policyengine/populace-uk-private`, with its local-area build routing
constituency and local-authority regions.

### Non-default dataset overlays

`certify_data_release` rewrites `data_releases.{country}` wholesale from the
certified release manifest or manifests. A staged artifact that is not part of
that certification and is deliberately not a default is registered under the
sibling `dataset_overlays.{country}` map:

```json
"dataset_overlays": {
  "uk": {
    "populace_uk_2023": {
      "data_package_name": "populace-data",
      "path": "populace_uk_2023.h5",
      "repo_id": "policyengine/populace-uk-private",
      "repo_type": "dataset",
      "revision": "populace-uk-2023-...",
      "sha256": "..."
    }
  }
}
```

`get_release_manifest` merges overlays into the resolvable dataset registry, so
`resolve_dataset_reference` and `managed_microsimulation` load them by name at
their own pinned, sha-verified revision. Overlays preserve the certified default
and every exact certified dataset key. Certification removes and reports overlays
whose keys it certifies in the new release. Certification warns about every
previously available bundle selector that stops resolving, including US aliases.
Re-add overlays for selectors that must stay loadable.

Datasets used automatically for a region type are not overlays. They are
certified into `data_releases.{country}.datasets`, and
`data_releases.{country}.region_datasets` maps each region type to its artifact
path. The national `default_dataset` remains unchanged. Ordinary bundle
installation downloads only that national default; a regional runtime is
responsible for materializing the additional certified dataset.

`data_releases.{country}.regional_release_kind` records how certification
routed those region types: `local_area` for a Microcosm local-area build, as
both countries' bundle entries record now. It is absent when nothing is
routed, for a legacy US per-state release, and in an entry certified before
the field existed. Earlier UK certifications also used `area_coded_national`
(see the data certification skill's "Earlier certifications").

Cross-package overlays must declare `data_package_name` and `repo_type`
explicitly. Ordinary artifacts inherit these values from the country release's
primary `data_package`. This prevents runtime code from guessing how a
repository should be addressed.

Earlier releases (policyengine 4.15.x–4.16.x) were certified through the
`PolicyEngine/policyengine-bundles` archive flow; those bundles remain the
historical record of their certifications.

## Two manifest layers

The architecture has two manifest layers with different responsibilities.

### 1. Data build manifest

Published by the data producer, as each build's `release_manifest.json` in
its own folder, `releases/<release>/<build>/`.

This answers:

- what bytes were produced
- how they were produced
- which exact model and core produced them

Abridged example (a Microcosm US national build):

```json
{
  "schema_version": 1,
  "release": "microcosm-us-2024-national",
  "build": "<build>",
  "built_at": "<build time>",
  "built_with_model_package": {"name": "policyengine-us", "version": "<version>"},
  "built_with_core_package": {"name": "policyengine-core", "version": "<version>"},
  "compatible_model_packages": [],
  "compatible_core_packages": [],
  "data_package": {"name": "microcosm-data", "version": "<version>"},
  "default_datasets": {"national": "populace_us_2024"},
  "artifacts": {
    "populace_us_2024": {
      "kind": "microdata",
      "role": "dataset",
      "repo_id": "policyengine/populace-us",
      "path": "populace_us_2024.h5",
      "sha256": "<sha256>"
    },
    "build_manifest": {
      "kind": "evidence",
      "repo_id": "policyengine/populace-us",
      "path": "build_manifest.json",
      "sha256": "<sha256>"
    }
  }
}
```

Notes:

- a build folder is never changed after it is published, and has no Hugging
  Face tag; certification pins the commit that holds it.
- each artifact's `path` is a bare file name inside the build's folder.
- `releases.json` at the repository root lists every build of each release,
  which one is current, and which are withdrawn.
- the build manifest is the authoritative provenance record for the artifact bytes.

### 2. Certified runtime bundle manifest

Published by `policyengine.py`.

This answers:

- which model and data artifact are supported together at runtime
- which exact dataset should be used by default
- which artifact checksum and provenance should be surfaced to users

Abridged example (`data_releases.uk` in `src/policyengine/data/bundle/manifest.json`):

```json
{
  "schema_version": 1,
  "policyengine_version": "<version>",
  "bundle_id": "uk-<version>",
  "country_id": "uk",
  "model_package": {
    "name": "policyengine-uk",
    "version": "<model version>"
  },
  "certified_data_artifact": {
    "data_package": {
      "name": "microcosm-data",
      "version": "<version>"
    },
    "build_id": "<build>",
    "dataset": "microcosm_uk_2024_25",
    "uri": "hf://policyengine/populace-uk-private/releases/microcosm-uk-2024-25-national/<build>/microcosm_uk_2024_25.h5@<commit>",
    "sha256": "<sha256>"
  },
  "certification": {
    "compatibility_basis": "compatibility_checked_exact_pair",
    "built_with_model_version": "<build's model version>",
    "certified_for_model_version": "<model version>",
    "core_binding": "certified",
    "certified_for_core_version": "<core version>",
    "data_build_id": "<build>",
    "certified_by": "policyengine.py bundle certification"
  },
  "default_dataset": "microcosm_uk_2024_25",
  "region_datasets": {
    "national": {
      "path_template": "releases/microcosm-uk-2024-25-national/<build>/microcosm_uk_2024_25.h5"
    }
  }
}
```

Notes:

- this is the user-facing reproducibility boundary
- apps and APIs should surface this bundle, not only country package versions
- a bundle may reuse a previously staged data artifact if compatibility is explicitly certified

## TRACE export

The internal build manifest and certified runtime bundle remain the operational source of
truth.

TRACE sits on top of those manifests as a standards-based export layer.

### What gets exported

`policyengine.py` emits a certified-bundle TRO for each supported country. The
composition pins four artifacts by sha256:

- the bundled country release manifest shipped in `policyengine.py`
- the country data release manifest resolved for the certified data package version
- the certified dataset artifact
- the country model wheel published to PyPI (hash read from the bundled manifest
  when present, otherwise fetched from the PyPI JSON API at emit time)

TROs use the public TROv vocabulary at
`https://w3id.org/trace/trov/0.1#`. Every artifact location in the TRO
is a dereferenceable HTTPS URI or a local path relative to the shipped
wheel. Certification metadata is carried as structured `pe:*` fields on
the `trov:TransparentResearchPerformance` node so downstream tooling can
read `pe:certifiedForModelVersion`, `pe:compatibilityBasis`,
`pe:builtWithModelVersion`, `pe:dataBuildFingerprint`, and `pe:dataBuildId`
without parsing prose. Every TRO also carries `pe:emittedIn` set to
`"github-actions"` or `"local"`; CI-emitted TROs additionally carry
`pe:ciRunUrl` and `pe:ciGitSha`.

The data producer should also emit a matching `trace.tro.jsonld` per
data release covering the release manifest and every staged artifact hash.
That is a data-producer concern and lives in its repositories.

#### Emitting a bundle TRO

From Python:

```python
from policyengine.provenance.manifest import (
    get_data_release_manifest,
    get_release_manifest,
)
from policyengine.provenance.trace import (
    build_trace_tro_from_release_bundle,
    serialize_trace_tro,
)

country = get_release_manifest("us")
tro = build_trace_tro_from_release_bundle(country, get_data_release_manifest("us"))
Path("us.trace.tro.jsonld").write_bytes(serialize_trace_tro(tro))
```

From the CLI:

```
policyengine trace-tro us --out us.trace.tro.jsonld
```

At release time, `scripts/generate_trace_tros.py` regenerates the bundled
`data/bundle/{country}.trace.tro.jsonld` files, and the
`Versioning` CI job commits them alongside the changelog so every published
wheel ships with the matching TRO.

#### Emitting a per-simulation TRO

```python
from policyengine.results import write_results_with_trace_tro

write_results_with_trace_tro(
    results,  # ResultsJson instance
    "results.json",  # where to write results
    bundle_tro=bundle_tro,  # loaded from the shipped bundle
    reform_payload={"salt_cap": 0},
    bundle_tro_url=(
        "https://raw.githubusercontent.com/PolicyEngine/policyengine.py/"
        "v3.4.5/src/policyengine/data/bundle/us.trace.tro.jsonld"
    ),
)
```

The `bundle_tro_url` is recorded on the performance node as
`pe:bundleTroUrl`. A verifier can fetch that URL, recompute its sha256,
and confirm it matches the `bundle_tro` artifact hash in the simulation
TRO's composition. Without this anchor, the bundle reference is only as
trustworthy as whoever produced the JSON.

#### Validating a received TRO

Structural validation:

```
policyengine trace-tro-validate path/to/tro.jsonld
```

The shipped schema at `policyengine/data/schemas/trace_tro.schema.json`
checks structural fields, canonical hex-encoded sha256s, the required
`pe:emittedIn`, and that `trov:hasLocation` uses HTTPS (or the
well-known local paths `results.json`, `reform.json`,
`bundle.trace.tro.jsonld`). The same schema is exercised in the test
suite against generated TROs.

Content validation (the verifier workflow a replication reviewer
should run):

```python
import hashlib, json, requests
from policyengine.provenance.trace import canonical_json_bytes

sim_tro = json.load(open("results.trace.tro.jsonld"))
perf = sim_tro["@graph"][0]["trov:hasPerformance"]

# 1. Fetch the bundle TRO from its pinned URL and recompute its hash.
bundle_bytes = requests.get(perf["pe:bundleTroUrl"]).content
bundle_hash = hashlib.sha256(canonical_json_bytes(json.loads(bundle_bytes))).hexdigest()

# 2. Compare against the hash recorded in the simulation TRO's composition.
recorded = next(
    a["trov:sha256"]
    for a in sim_tro["@graph"][0]["trov:hasComposition"]["trov:hasArtifact"]
    if a["@id"].endswith("bundle_tro")
)
assert bundle_hash == recorded, "bundle_tro_url content does not match sim TRO"

# 3. Confirm the fingerprint recorded on the performance matches the
#    fingerprint inside the fetched bundle.
bundle = json.loads(bundle_bytes)
bundle_fp = bundle["@graph"][0]["trov:hasComposition"]["trov:hasFingerprint"][
    "trov:sha256"
]
assert perf["pe:bundleFingerprint"] == bundle_fp
```

A sim TRO with a swapped `bundle_tro` dict but a truthful
`pe:bundleTroUrl` will fail step 2; a sim TRO with both swapped will
fail step 3.

#### Known limitations

- TROs are emitted unsigned. A signed attestation (sigstore or in-toto)
  is a future addition that will bind TROs to a trusted-system key.
- The bundle composition does not yet pin a transitive lockfile
  (`uv.lock`/`poetry.lock`), a Python interpreter version, or an OS. AEA
  reviewers may demand these; the schema is extensible.
- The model wheel is hashed by PyPI's published sha256. If a wheel is
  yanked and re-uploaded under the same version, the hash will change
  and the TRO becomes invalid — which is the correct behaviour.
- Country data packages whose data release manifest is private require
  `HUGGING_FACE_TOKEN` at emit time. The regeneration script skips
  countries whose data release manifest is unreachable so a partial run
  does not block other countries.

### Preservation mirroring (Zenodo)

Hugging Face hosts the primary artifacts but publishes no preservation
commitment — its DOIs are short URLs that are deleted with the repo.
Zenodo publishes a preservation policy and mints real DOIs, so every
certified release's *certification record* (the bundle manifest, the
bundle TRO, and the data release manifest) should also live there:

```bash
ZENODO_TOKEN=... policyengine zenodo-mirror us            # draft deposit
ZENODO_TOKEN=... policyengine zenodo-mirror us --publish  # mint the DOI
policyengine zenodo-mirror us --sandbox                   # rehearsal
```

The deposit output includes `PreservationMirror` entries (host, URL,
DOI, sha256, timestamp) ready to merge into the data release manifest's
`preservation_mirrors`/`preservation_dois` fields, which the bundle TRO
then naturally carries on the next regeneration.

Two deliberate safety properties:

- **Licence gate.** `--include-dataset` deposits the dataset bytes too,
  but only when the source Hugging Face repo is publicly readable. A
  private source repo (the UK microdata, under UK Data Service licence)
  is refused unconditionally — the certification record still mirrors,
  because the manifests and TRO contain only hashes and version pins,
  which is exactly what makes a future copy of restricted data
  verifiable without redistributing it.
- **Deliberate publishing.** Deposits are drafts by default and carry
  no licence unless `--license` is passed; minting the DOI is an
  explicit `--publish`.

Tokens come from `ZENODO_TOKEN` (create one under Zenodo →
Applications → Personal access tokens, with `deposit:write` and
`deposit:actions` scopes).

### What TRACE does not replace

TRACE is not the source of truth for compatibility policy.

In particular, TRACE does not decide:

- whether a new model version can safely reuse an existing data artifact
- how the compatibility check decides that a build serves a model version
- which staged artifact becomes a supported runtime default

Those decisions still belong to the country data build manifest and the
`policyengine.py` certified runtime bundle.

### Why we still want it

TRACE adds three things our internal manifests do not provide by themselves:

- a standard declaration format for provenance exchange
- a composition fingerprint over the exact artifacts in scope
- a better external surface for papers, audits, and reproducibility reviews

That is why the recommended design is:

- internal manifests for build/certification control
- generated TRACE TROs for standards-based export

## Compatibility rule

The architecture avoids forcing a new data build for every harmless country
model release. A build made with one model version may be certified for
another only when compatibility is shown explicitly, and the same rules apply
to US and UK builds.

### The compatibility check

`python scripts/bundle.py check-compatibility` checks one Microcosm build
against one model version, from a checkout of .py:

- the build's manifest passes `certify-data`'s metadata checks;
- every microdata H5 file, verified against its SHA-256, stores no column
  that the build's model defines and the new model does not;
- a fixed 2,000-household sample of each file runs through .py under exactly
  the new model's PyPI wheel and the core, with finite, positive weighted
  totals for net income, income tax and the main benefits.

A pass writes a record naming the build by the SHA-256 of its
`release_manifest.json`, the model by its wheel's SHA-256, and the core. The
[data certification](engineering/skills/data-certification.md#the-compatibility-check)
skill describes the check in full.

### Certification rules

`policyengine.py` may certify a build for a model version only if one of the
following is true:

1. the model version exactly matches the build's `built_with_model_package`
   (`compatibility_basis: built_with_model_package`)
2. the compatibility check passed for exactly this build, model wheel and core
   (`compatibility_basis: compatibility_checked_exact_pair`). `certify-data
   --compatibility-record` (or `--regional-compatibility-record` for the
   local-area build) certifies on the record and stores it in
   `src/policyengine/data/compatibility/<country>.json`; a model loads the
   certificate only for that build, wheel and core
3. the data publisher's `compatible_model_packages` covers the model version
   (`compatibility_basis: legacy_compatible_model_package` — the publisher's
   claim, recorded with a warning and made good by the test suite passing on
   the pinned pair)

If none is true, certification fails hard and a new data build, a passed
compatibility check or a published compatibility claim is required.

## Artifact states

Artifacts should move through explicit states:

- `staged`: built and published by the data producer and available for inspection or later certification
- `certified`: referenced by a released `policyengine.py` runtime bundle
- `deprecated`: no longer recommended for new use, but still reproducible

The key point is that `staged` and `certified` are different states. A staged artifact is not automatically part of a supported runtime release.

## Release workflow

The same for the US and the UK:

### A new model release

1. The country model package publishes version `M` to PyPI.
2. At 06:17 UTC on the next Tuesday or Friday, if `M` is still the newest
   version on PyPI (a version released and then superseded before the run is
   not checked automatically; run the workflow by hand for it),
   `.github/workflows/check-model-compatibility.yaml` runs `certify-build` for
   `M` on the national and local-area builds the bundle pins: the
   compatibility check on each build not made with `M`, then certification
   on its record.
3. A pass opens a draft pull request from branch
   `certify/<country>/<national build>/<local-area build>/<model package>-M`; a failure opens or comments on the
   country's "Model compatibility check failed" issue, and no data rebuild
   starts.
4. A person reviews and merges the pull request, and the next
   `policyengine.py` release ships a runtime bundle certifying the existing
   builds for `M`. Pull requests for earlier versions stay open, so any
   version that passed can be chosen.

### A new policyengine-core release

1. `policyengine-core` publishes version `C` to PyPI.
2. At 06:17 UTC on the next Tuesday or Friday, if `C` is still the newest
   version on PyPI, the bundle doesn't pin it, and no pull request or branch
   exists yet for `C` on both countries' current pins,
   `.github/workflows/check-model-compatibility.yaml` runs `certify-build
   --core-version C` for the US, then for the UK on top of the US result,
   each with the model version and the national and local-area builds the
   bundle pins: the compatibility check on each build, then certification on
   its record.
3. When both countries pass, it opens one draft pull request moving the core
   pin to `C`, from branch `certify/core/policyengine-core-C/<digest of both
   countries' pinned builds and model versions>`; when either fails, it
   opens or comments on the "policyengine-core compatibility check failed"
   issue, and no data rebuild starts.
4. A person reviews and merges the pull request, and the next
   `policyengine.py` release ships a runtime bundle certifying both
   countries' existing builds for `C`.

### A country release that needs another core version

A scheduled model check keeps the pinned core, and a scheduled core check
keeps the pinned model versions, so neither can certify a `policyengine-us`
or `policyengine-uk` release that needs a core version the bundle doesn't
pin. A run started by hand can move them together:

1. A person starts `.github/workflows/check-model-compatibility.yaml` with
   `check: core`, the `core_version`, and the version of one or both country
   packages in `us_model_version` and `uk_model_version`.
2. The run certifies the US builds, then the UK builds on top of the US
   result, each for that core version and the country's named version. A
   country that isn't named keeps its pinned version.
3. When both countries pass, it opens one draft pull request moving the core
   pin and each named country's pin; when either fails, it opens or comments
   on the "policyengine-core compatibility check failed" issue.
4. A person reviews and merges the pull request, and the next
   `policyengine.py` release ships a runtime bundle with all the new pins.

### A new data build

1. Microcosm publishes a build in its own folder and lists it in
   `releases.json`.
2. A person runs `certify-build` with the new national build, the local-area
   build and the model version (the build's own by default; the bundle's
   current pin when that is newer, so the pin doesn't move back), following the
   [Microcosm certification runbook](engineering/runbooks/microcosm-certification.md).
3. Its draft pull request is reviewed and merged, and the next
   `policyengine.py` release ships a runtime bundle that points to the new
   build.

## Implementation guidance

Microcosm's build manifests record the build's model and core
(`built_with_model_package`, `built_with_core_package`) and publish each build
in an immutable folder. They could still add:

- the model package's git SHA
- calibration target snapshot metadata

The target implementation in `policyengine.py` should add:

- hard validation of bundle certification rules
- explicit runtime bundle metadata on simulations, APIs, and app responses
- checksum-backed dataset resolution from the certified bundle manifest

The checksum-backed runtime resolution described above is now implemented.
Managed materialization is Hugging Face-only; GCS is not a dataset source.

## Why not let `policyengine.py` build all country data directly?

Because that would centralise the wrong concerns:

- country-specific private data handling would move into the generic orchestration layer
- country-specific build logic would move into the generic orchestration layer
- expensive build failures would block the top-level runtime package more often
- provenance would still originate in the country data pipeline, so `policyengine.py` would not actually eliminate the need for the country build manifest

`policyengine.py` should be the certification boundary, not the country data build system.
