# Data certification

Use this skill when certifying a country data release for `policyengine.py`,
or reviewing a certification change.

## What certification is

A data release is published on Hugging Face with a release manifest: per-
artifact repo/revision/sha256 pins, build provenance, compatibility claims,
and region dataset templates. Certification asserts that *this*
`policyengine.py` release, with the model package pinned in
`pyproject.toml`, serves that data release. The assertion rests on one of the
[compatibility bases](#compatibility-bases) and is made good by the test
suite passing on the exact pinned pair in the certification pull request's CI.

There is no intermediate bundle repo. The `data_releases.{country}` entry in
`src/policyengine/data/bundle/manifest.json` is derived directly from the data
release manifest.

## Certifying a build

US and UK Microcosm builds are certified the same way, with one command:

```bash
python scripts/bundle.py certify-build --country <us|uk> \
  --national-build <national build> \
  --local-area-build <local-area build> \
  --push --open-pr
```

It checks each build not made with the model version against it (with
`--core-version`, also each build made on another core), certifies the national build
with its regional route, regenerates everything derived from the bundle, and
opens a draft pull request. The model version defaults to the national
build's own; `--model-version` certifies the builds for another. Certifying
moves the bundle's model pin to that version, so when the bundle already pins
a newer model, pass that pin as `--model-version` to keep it. The
[Microcosm certification runbook](../runbooks/microcosm-certification.md)
gives the steps, every option and what the pull request should change.

For a new model or `policyengine-core` release you usually run nothing:
the [scheduled workflow](#the-scheduled-workflow) checks each country's
newest model release, and the newest core release against both countries,
twice a week and opens the pull request itself.

### Builds in their own release folders

Microcosm publishes each build in its own folder,
`releases/<release>/<build>/`, in `policyengine/populace-us` and
`policyengine/populace-uk-private`. A build is never changed after publishing
and gets no Hugging Face tag. The repository's root `releases.json` records
which build of each release is current. That build's `release_manifest.json`
names its `release` and `build` as strings, for example
`microcosm-uk-2024-25-national` and
`uk-frs-calibration-attempt-20261019T083323Z-6cba5d71`. A build is certified
from its own folder, at a commit that holds it:

```bash
python scripts/bundle.py certify-data --country uk --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-uk-private@<commit>/releases/<release>/<build>/release_manifest.json"
```

`certify-build` finds that commit itself (the last commit of the build's
`release_manifest.json` on `main`) and runs `certify-data` for you. The rules
`certify-data` applies:

- The URI must be the build's own folder: a manifest that names another
  release or build than the folder it was read from is refused.
- The repository's `releases.json` at `main` must list the build and must not
  mark it withdrawn, or certification refuses it. A local-area release passed
  with `--regional-manifest-uri` is checked the same way. Which build is
  `current` doesn't matter: a certificate pins one build.
- The whole record must also be one the release writer's parser
  (microcosm-emitter's `ReleasesRecord.parse`) accepts, or certification
  refuses it. policyengine.py repeats the writer's rules: exactly the keys the writer
  writes, at every level; `schema_version` 1; safe release and build names and
  valid roles; a non-empty `published_at` and a boolean `withdrawn` on every
  build; a `default` that is null or a listed release; a `current` that is null
  or a listed build that isn't withdrawn; and at most 4 MiB.
- The build's own files are pinned at `releases/<release>/<build>/<file>` and
  at the URI's revision, whatever revision their manifest entries name. Each
  one's `path` must be a bare file name, alone or after the folder, as the
  release writer publishes it; a nested path, a `.` or `..` segment or a
  backslash is refused. Artifacts from other repositories keep their own pins.
- The build's details are at the manifest's top level: `built_at`,
  `built_with_model_package` and `built_with_core_package`. They are read as
  the build's own, as an older manifest's `build` object holds them, so the
  `built_with_model_package` basis, the data build fingerprint and the TRO's
  start time apply as before. A dump writes them back at the top level.
- The certificate names the build by `build`
  (`data_releases.<country>.version`, the certification's `data_build_id` and
  the changelog fragment name), so two builds of one release never match.
- At import, a remote manifest that names another release or build than the
  bundle's pinned folder is refused, even when the bundle carries a
  certificate. Import doesn't read `releases.json`: a build withdrawn after it
  was certified keeps loading in every installed .py release whose bundle pins
  it. Certifying again changes only the .py releases published afterwards.

A repository is read in one layout. Once it has `releases.json` (both
Microcosm repositories do), a manifest address with a tag instead of a build
folder, primary or `--regional-manifest-uri`, is refused. Only Hugging Face's
404 for `releases.json` means a repository has none; a 404 whose error code
is `RepoNotFound` or `RevisionNotFound`, or any other failure, refuses
certification. [Earlier certifications](#earlier-certifications) records how
builds were certified before the build folders.

### Compatibility bases

The certificate's `compatibility_basis` says why the build may run with the
pinned model version. Certification refuses a build that has none of them:

- **`built_with_model_package`.** The model version is the one the build was
  made with (`built_with_model_package` in its manifest).
- **`compatibility_checked_exact_pair`.** `check-compatibility` passed for
  exactly this build, model wheel and core (see
  [the compatibility check](#the-compatibility-check)).
  `certify-data --compatibility-record <file>` certifies on that record, and
  `--regional-compatibility-record <file>` routes regions to the local-area
  build on its own record. The record is stored in
  `src/policyengine/data/compatibility/<country>.json`, and a model accepts
  the certificate at load time only when that file holds a matching record
  for the running model and core. The certificate names the core it ran
  with. Certification refuses a record for other manifest bytes, another
  build, model, wheel or core, and a record for the build's own model on
  the build's own core, which is certified on `built_with_model_package`.
  Commit the records file with the bundle.
  `certify-build` uses this basis whenever the model is not the build's own
  and, with `--core-version`, whenever the core is not the one the build was
  made with.
  Such a certificate always binds its core (`core_binding: certified`), and
  the record's core takes the place of the release's core claims: the core
  claim check below doesn't apply to it.
- **`legacy_compatible_model_package`.** The publisher's
  `compatible_model_packages` claim covers the model version. It is recorded
  with a warning; the claim is made good only by this repository's test suite
  passing on the pinned pair. A compatibility record replaces it when both
  apply.
- **`qualified_exact_pair` (removed).** The basis of the retired UK
  qualification workflow. No .py release pinned a certificate on it.
  Certification no longer offers it, and a model refuses to load a bundle
  whose certificate names it.

### The compatibility check

```bash
python scripts/bundle.py check-compatibility --country <us|uk> \
  --manifest-uri "hf://dataset/<repo>@<commit>/releases/<release>/<build>/release_manifest.json" \
  --model-version "<model version>" \
  [--core-version "<policyengine-core version>"] \
  --work-dir <folder for downloads> \
  --output record.json
```

It checks one build against one model version and runs from a checkout of
.py, with a Hugging Face token that can read the build in
`HUGGING_FACE_TOKEN` or `HF_TOKEN`. It refuses a build whose own model and
core are the versions given: certify that on `built_with_model_package`. The
build's own model on another core is checked like any other model. It passes
only when all of these hold:

1. The build's manifest passes the checks `certify-data` makes before it
   downloads anything: a listed build in its own release folder, a recorded
   build model and core, and a SHA-256 for every microdata H5 file.
2. Each H5 file, downloaded and verified against the manifest's SHA-256,
   stores no column that the build's model defines and the new model does
   not. The build's model is read in a throwaway `uv run --isolated` with the
   build's model and core versions; the new model in the sample run's
   environment.
3. Each file loads through .py, with every household in it, under exactly the
   new model's PyPI wheel (checked against PyPI's SHA-256) and the core.
4. A 2,000-household sample of each file runs under that model and core, and
   every headline variable has a finite, positive weighted
   total: `household_net_income` and `income_tax`, plus `universal_credit`,
   `child_benefit`, `state_pension`, `pension_credit` and `housing_benefit`
   for the UK, and `snap`, `ssi` and `social_security` for the US.

The sample is fixed by the household IDs: each ID, written as its decimal
integer, is ranked by the SHA-256 of
`policyengine-compatibility-sample-v1:<id>`, and the 2,000 lowest-ranked are
kept (every household when a file has 2,000 or fewer). The core defaults to
the bundle's pin. The `--work-dir` folder holds the downloaded wheel and H5
files; files already there with the expected SHA-256 are reused.

A file up to 1.5 GB is loaded whole. A larger one, such as the US local-area
file, needs more memory than a standard GitHub-hosted runner has, so it is
split by household into parts of about 1.5 GB or less. Each part is loaded in
a process of its own, one after another, and the sample is run from a file
that holds only those households. Every row must be in exactly one part, so
such a file fails the check when a person's household is missing, when a unit
has no people, or when a unit's people live in more than one household. A file
loaded whole isn't checked for these. A pass doesn't show that a machine can
load the file whole.

A pass writes the record to `--output`: the build, named by the SHA-256 of
its `release_manifest.json`; the model, named by its wheel's SHA-256; the
core version; the sample's method and the SHA-256 of its IDs; and each file's
result. A failure exits 1 and says why.

### The scheduled workflow

`.github/workflows/check-model-compatibility.yaml` runs at 06:17 UTC on
Tuesdays and Fridays, and by hand for one or both countries, with an
optional model version for a single country. For
each country whose newest `policyengine-us` or `policyengine-uk` release the
bundle doesn't pin yet, and whose certification branch has never had a pull
request and doesn't exist, it checks each build the bundle pins with that
version in a job of its own (`certify-build --check-only`), then certifies
them on those results (`certify-build --in-place --check-results`). A pass
opens a draft pull request from branch
`certify/<country>/<national build>/<local-area build>/<model package>-<version>`; a failure
opens or comments on the country's "Model compatibility check failed" issue.
A person reviews and merges the pull request; earlier ones stay open.

The same runs check the newest `policyengine-core` release (or a version
given by hand with `check: core`) when the bundle doesn't pin it yet. Each of
both countries' builds is checked in a job of its own. One job then runs
`certify-build --in-place --check-results --core-version <version>` for the US
with its pinned model version and builds, commits the result in its
checkout, and then does the same for the UK on top of that commit; the UK
run's strict check covers both countries. Only
when both pass does it open one draft pull request moving the core pin,
from branch `certify/core/policyengine-core-<version>/<digest of both
countries' pinned builds and model versions>`. A failure opens or comments
on the "policyengine-core compatibility check failed" issue. For a country
release that needs another core version, a run started by hand with
`check: core` also takes `us_model_version` and `uk_model_version`, and its
pull request moves the core pin and each named country pin together. The
[runbook](../runbooks/microcosm-certification.md#the-scheduled-workflow) has
the details.

A run started by hand from a branch other than `main` checks that branch and
commits the certification to it, for a pull request that moves a pin itself;
see [the runbook](../runbooks/microcosm-certification.md#running-it-on-a-pull-requests-branch).

### Regional routes

US state and congressional-district regions, and UK constituency and
local-authority regions, are row filters over one shared, certified
local-area dataset. Certify a national build with one of these routes
(`certify-build` options; `certify-data` takes the matching manifest flags):

- **A local-area build** (`--local-area-build`, or `certify-data
  --regional-manifest-uri`). Its release manifest must declare
  `dataset_role: non_default_local_area`, `is_default: false`, no default
  datasets, and exactly one pinned H5 microdata artifact. Certification
  records `regional_release_kind: local_area`. For the UK, the default region
  registry then includes all 650 constituencies and 361 local authorities;
  policyengine-sim-api accepts a UK default without area codes
  (`constituency_code_oa`, `la_code_oa`) only when both are routed.
- **The local-area build the bundle routes to now**
  (`--keep-regional-release`).
- **No local-area build** (`--drop-regional-release`). Area regions then
  filter the national dataset.

Certification checks that the local-area build serves the pinned model, by
its own build model, a compatibility record or its compatibility claims;
checks its core claims as for the national build (below), unless a
compatibility record names the core it ran with instead; and HEAD-checks
every artifact it carries.

Certification writes each dataset's path in its build folder, for example
for the US:

```json
"region_datasets": {
  "national": {"path_template": "releases/microcosm-us-2024-national/<build>/populace_us_2024.h5"},
  "state": {"path_template": "releases/microcosm-us-2024-local/<build>/populace_us_2024_acs_local.h5"},
  "congressional_district": {"path_template": "releases/microcosm-us-2024-local/<build>/populace_us_2024_acs_local.h5"}
}
```

The local-area artifact is a second entry in `data_releases.<country>.datasets`;
it is not a dataset overlay and it never replaces the national
`default_dataset`. If a Microcosm release publishes derived `states/*.h5` or
`districts/*.h5` files for compatibility checks, certification omits them
from the runtime bundle.

#### An older local-area build, on an accepted mismatch

`certify-build` checks the local-area build against the model version with
the compatibility check, so an accepted mismatch is needed only when that
check can't be run and a reviewer accepts routing regions to a local-area
build that neither was built with nor claims the target model. Run
`certify-data` by hand with a reason and a byte-bound audit of the build's
input columns. First audit the actual local H5 with the exact target model
installed; the audit also needs `uv` and access to PyPI:

```bash
.venv/bin/python scripts/audit_regional_input_surface.py \
  --regional-manifest-uri "hf://dataset/<repo>@<commit>/releases/<local-area release>/<build>/release_manifest.json" \
  --artifact "<dataset name>=/local/<file>.h5" \
  --model-version "<model version>" \
  --audited-by "<reviewer>" \
  --limitation "<what the build model and the target differ in>" \
  --output regional-input-surface.json

.venv/bin/python scripts/bundle.py certify-data --country <us|uk> --data-producer populace \
  --manifest-uri "hf://dataset/<repo>@<commit>/releases/<national release>/<build>/release_manifest.json" \
  --regional-manifest-uri "hf://dataset/<repo>@<commit>/releases/<local-area release>/<build>/release_manifest.json" \
  --accept-regional-model-mismatch "<who accepted it and why>" \
  --regional-input-surface-evidence regional-input-surface.json \
  --model-version "<model version>"
```

The audit compares the entity-table columns the H5 actually stores, in each
period, with two models: the build model and core the regional manifest
records (`built_with_model_package` and `built_with_core_package`), and the
target. The build model is the baseline:

- **Dropped columns** are stored columns the build model defines and the
  target does not. The target's loaders skip them. Certification refuses
  **any dropped column**; there is no override.
- **Never-modelled columns** are stored columns neither model defines:
  Microcosm's own area codes (among them `constituency_code_oa` and
  `la_code_oa`), build and source ids, clone indices and SPI donor fields.
  No model ever loaded them, so they are recorded, not refused.
- **Defaulted inputs** are target inputs the file does not store, after the
  target's input aliases, that were not inputs of the build model. Area runs
  default them where the build model did not. Inputs absent under both
  models are not changes.

The audit reads the build model's variables and inputs in a throwaway
`uv run --isolated --no-project --no-config --default-index
https://pypi.org/simple --exclude-newer <built_at> --with
<model package>==<build> --with policyengine-core==<core>` environment, so
it needs `uv` and access to PyPI. `--isolated` makes the environment fresh:
without it, uv reuses an environment that already meets both pins, such as
a `.venv` in the working directory, and neither the index nor the cutoff
applies. `--exclude-newer` is the manifest's build time, so the build
model's other dependencies resolve as they did then, and every `UV_*`
setting except the cache, Python-install and connection ones is removed. A
regional manifest that does not record both build versions has no
baseline, and one without `built_at` cannot be read as of its build; the
audit refuses both. The evidence binds the regional release identity,
original manifest bytes, actual H5 bytes, both build versions and the exact
target model version, and keeps both models' full variable and input lists.

Certification does not trust those lists. It reads the target model in
process, so the environment that runs `certify-data` must have the target
model installed, as the audit's does, and reads the build model again with
`uv`; any list or input alias that differs refuses. Only the stored columns
rest on the auditor's word: they cannot be re-read without the H5, and the
evidence binds them to its SHA-256. The record says so, with
`stored_columns: auditor_attested`. Certification then recomputes all three
lists and refuses missing or mismatched evidence, including evidence without
`schema_version: 2`. It records the never-modelled columns, every defaulted
input and the free-text limitations in the validated
`regional_certification`, and adds one limitation naming the defaulted
inputs; the bundle hash binds that record.

Model dataset loaders silently skip columns absent from the model's
variables (policyengine-uk 2.147.2's
[generic dataset loader](https://github.com/PolicyEngine/policyengine-uk/blob/fe0b99a36bd309a722b19937345e34290cb6dd73/policyengine_uk/simulation.py#L1113-L1127)
and
[UK multi-year loader](https://github.com/PolicyEngine/policyengine-uk/blob/fe0b99a36bd309a722b19937345e34290cb6dd73/policyengine_uk/simulation.py#L1186-L1196)
both use `continue` without warning). A removed or renamed input can
therefore disappear silently at runtime; the audit, like the compatibility
check, must catch that column loss before certification.

The national certificate never widens. Area status remains `uncertified`:
the certificate still covers the national dataset only (#685). TRACE
carries the whole regional record, evidence included, separately from the
national certification. A UK area run's execution receipt carries a summary
of it (both model versions, the reason, the three lists and the
limitations) and `record_sha256`, the digest of the whole record; check it
with `verify_regional_certification`. A national receipt carries none: its
`certificate_sha256` already digests the record. .py writes execution
receipts for UK results only, so a US run carries no per-run record; the US
record is `data_releases.us.regional_certification` in the bundle manifest
and the US TRO. An empty or invisible reason, a release that already covers
the target model, or a missing regional release refuses. The regional core
checks still apply. Re-certifying with `--drop-regional-release` removes the
regional record, routes and artifact.

The US audit differs from the UK's in three ways:

- **The file layout.** The audit reads either layout .py's US loader reads,
  and only names, never values. The Microcosm ACS-local release stores entity
  tables, one per US entity (`person`, `household`, `tax_unit`, `spm_unit`,
  `family`, `marital_unit`), with `_time_period` naming its year; every entity
  table is required, and a file storing them by year (`person/2024`) refuses,
  since .py's US loader and policyengine-us's `Microsimulation(dataset=<path>)`
  read single-year files only. A file in PolicyEngine core's variable/period layout (an
  H5 group per variable, holding an array per period, and a `person_id`
  group) is read by group and period names; a top-level dataset there is file
  metadata, and a period that is not a year refuses. A file in neither layout
  refuses.
- **The input aliases.** policyengine-us renames inputs; .py maps a stored
  legacy column onto its live input (`LEGACY_INPUT_RENAMES`), when the target
  defines the live name and not the legacy one, and the file stores the
  legacy column but not the live one (in any period, for the variable/period
  layout). The audit records the target's pending renames as `input_aliases`.
  For entity tables .py checks the live input's own entity table; the audit,
  whose evidence keeps one column list per file, checks across all of them,
  so a legacy column stored in another entity's table would count as mapped.
  Where a rename applies, it counts the live input as supplied and the legacy
  column as neither dropped nor never modelled; where it doesn't, the legacy
  column is classified like any other. Certification re-reads the renames
  from the installed target, without loading .py's US model.
- **The models.** The build model is read with `--with policyengine-us==<build>`,
  and certification runs with the target policyengine-us installed.

After the receipt schema changes, refresh the Budget dashboard's vendored
`tests/fixtures/w4/execution_receipt.v1.schema.json` from
`src/policyengine/data/schemas/execution_receipt.v1.schema.json`.

### The core

The bundle has one core pin, `packages.policyengine-core`, shared by every
country. A certificate says how it covers it:

- **`core_binding: bundle_pin` (the default: no `--core-version` and no
  compatibility record for either build).** The
  certificate names no core and certifies whatever core the bundle pins, so
  the pin can move with another country without re-certifying this one.
  Certification checks the pin against each release's build-time core and
  core claims, and warns, without refusing, when the pin is outside them.
  `bundle.py check --include-tros --strict-tros` warns the same way when the
  pin later moves outside the claims. Receipts then certify the pin without
  the release's claim; the warning, the certificate and its TRO say so.
- **`core_binding: certified` (`--core-version`).** The certificate names the
  core (`certified_for_core_version`). Certification refuses a core that a
  release neither was built with nor claims, and the strict check refuses a
  pin that differs from the named core, so moving the core needs a
  re-certification first. `certify-build --core-version` also moves the
  bundle's core pin to it. When the other country's certificate names the
  core pinned before, `certify-build` leaves only that comparison out of its
  strict check (`bundle.py check --include-tros --strict-tros
  --pending-core-country <country>`), regenerates no household snapshots
  (loading that country's model would refuse its certificate on the new
  core; the second run regenerates them all), names the country in its output and pull request
  body, and refuses `--push` and `--open-pr`. It prints the command that
  certifies that country for the same core in the same checkout with
  `--in-place`; commit each run's changes, and push after the second run,
  whose checks cover both countries (see the
  [runbook](../runbooks/microcosm-certification.md#options)).
- **A certificate on a compatibility record** always has `core_binding:
  certified`, naming the core the check ran with (the bundle's pin, unless
  `--core-version` named another), even without `--core-version`. This holds
  when either build has a record: the other build's core claims are then
  checked against that core and refuse instead of warning, for example a new
  national build certified for its own model with `--keep-regional-release`
  while the local-area build is on a record. The record
  takes the place of the release's core claims, and a model accepts the
  certificate only with that core. So every certification the
  [scheduled workflow](#the-scheduled-workflow) makes for a model other than
  the build's own must be made again before the core pin moves. The
  workflow's core check does that for both countries' pinned builds and
  model versions, in the pull request that moves the pin.

Use the default unless a release must not run on any other core.

### Re-certifying a routed bundle

Certification rewrites `data_releases.<country>` from the manifests it is
given. While the bundle routes regions (`regional_source_manifest_uri` is set),
a `certify-data` run without `--regional-manifest-uri` is refused; pass the
current regional release again (or its replacement), or
`--drop-regional-release` to remove the routing on purpose. The two flags
cannot be combined. `certify-build` always asks for one route.

An overlay may never shadow a certified dataset name, so certification removes
any `dataset_overlays.<country>` entry whose name the new release certifies.
`bundle.py check` refuses a bundle with an overlay that shadows a certified
name.

Removed overlays do not come back by themselves. Certification warns about
every dataset name that stops resolving. After a certification that stops
certifying a name that must stay loadable, re-add its overlay from the
previous bundle, as #685 did for `enhanced_frs_2024_25`, `frs_2024_25` and
their `_tiny` files.

### What a certification changes

`certify-data` fetches and validates the manifest (every artifact must carry
a revision pin; the certified dataset must be reachable), writes the
canonical bundle manifest, exact-pins the country model package in that same
manifest, regenerates derived bundle metadata, and writes a Towncrier
changelog fragment. `certify-build` then regenerates the lock, the TRACE
sidecars, the certified constants tests pin and the household snapshots, and
runs `bundle.py check --published-spm --include-tros --strict-tros`. The
pull request's CI runs the test suite; don't run the full suite locally.

Private data (UK) requires `HUGGING_FACE_TOKEN` or `HF_TOKEN`.

A certification PR should normally change only:

- `src/policyengine/data/bundle/manifest.json` (+ `{country}.trace.tro.jsonld`)
- `src/policyengine/data/compatibility/<country>.json`, on a compatibility
  record
- `pyproject.toml` and `uv.lock`, when a pin moved
- one Towncrier fragment under `changelog.d/`
- test constants/snapshots that pin certified versions

## Validation semantics

Hard failures (certification refuses): missing national default dataset,
default dataset absent from artifacts, any artifact without a revision pin,
unreachable certified dataset, missing required supplemental release files
(for example Microcosm-US `us_source_coverage.json`), a build outside its own
release folder or not listed in `releases.json`, a withdrawn build, a tagged
manifest address in a repository with `releases.json`, a malformed shared
local-area release or legacy per-state artifacts when
`--regional-manifest-uri` is used, a regional release that does not serve the
pinned model version, an unreachable regional artifact, a re-certification
that would silently drop regional routing, a compatibility record that names
another build, wheel or core, unknown country.

Certification refuses a model version that none of the
[compatibility bases](#compatibility-bases) covers: a new data build, a
passed compatibility check or a published compatibility claim is required.

Warnings (recorded, not blocking): artifacts without sha256, the
publisher-claim basis, and a core pin outside a release's core claims under
`core_binding: bundle_pin`.

## UK Universal Credit coverage and quoted UK figures

Universal Credit coverage is checked when Microcosm builds the data, not
when .py certifies it. Microcosm's UK build check
`uk_universal_credit_coverage` (PolicyEngine/microcosm#1880, merged on
4 December 2026; builds made with older Microcosm code never ran it) refuses
any national or local-area build whose Great Britain benefit units on
Universal Credit, or whose Universal Credit spend, is more than 10% from the
DWP Stat-Xplore and OBR figures the build calibrates to, and allows no
exception. It measures the build with the policyengine-uk version the build
was made with. `certify-build` does not repeat it, for that version or for
another version certified on a compatibility check.

Before quoting any figure from UK data in a PR, apply the UKDS output
rules: no unit-record values, no cells under 10 unweighted cases, no
differencing.

## Release runbooks

Concrete, fill-in-the-id runbooks live under `docs/engineering/runbooks/`.
[`runbooks/microcosm-certification.md`](../runbooks/microcosm-certification.md)
is the US and UK certification procedure.

## Earlier certifications

This section is history. Current .py refuses the tagged addresses below for
`policyengine/populace-us` and `policyengine/populace-uk-private`, which now
have `releases.json`; certify every build from its own folder.

**Tagged release folders.** Before the build folders, each build of a
Microcosm release rewrote that release's `releases/<release-id>/` folder, and
each build was pinned by a Hugging Face tag. Certification read:

```text
hf://dataset/policyengine/populace-uk-private@<cut-tag>/releases/<release-id>/release_manifest.json
hf://dataset/policyengine/populace-us@<tag>/releases/<tag>/release_manifest.json
```

Microcosm recorded the release name as `build.build_id` and the tag in
`build.cut_tag`, and certification used the tag as the build id. The US
runbook of that time passed `@$NATIONAL_RELEASE_ID/releases/$NATIONAL_RELEASE_ID/`
and `@$LOCAL_AREA_RELEASE_ID/releases/$LOCAL_AREA_RELEASE_ID/` for the
national and local-area releases.

**The enhanced FRS as the UK area route.** Before a UK local-area build
existed, UK area regions were routed to a certified policyengine-uk-data
release whose households carried area codes
(`--regional-release-kind area_coded_national`, with
`--regional-manifest-uri "hf://model/policyengine/policyengine-uk-data-private@<revision>/releases/<version>/release_manifest.json"`).
Certification carried its `enhanced_frs_2024_25` and its area weight
matrices, recorded `regional_release_kind: area_coded_national`, and left
area regions out of the default registry. A rollback to policyengine-uk-data
with `--drop-regional-release` removed the enhanced FRS overlays. No current
certification uses this route.

**The UK qualification workflow.** `certify-uk-release.yaml` qualified each
new policyengine-uk wheel or uk-data release before promotion and recorded a
receipt for each pair it accepted, certified on the basis
`qualified_exact_pair`. The compatibility check and the scheduled workflow
replace it. The workflow was removed first, and its code, data files, tests
and basis afterwards. Its receipts are kept on the
`uk-qualification-ledger` branch.

**The UK default switch (policyengine.py#685, October 2026).**

- **UC floor.** The Microcosm UK national build
  `microcosm-uk-2024-25-national-20261019T083323Z-6cba5d71` became the default
  with benefit units at 0.897 of the floor's 6.7m benchmark; spend passed at
  0.959. The floor's benchmarks were not the figures Microcosm calibrates to
  (DWP Stat-Xplore's 6.2m households on Universal Credit in payment, and its own
  OBR spend figure), so their definitions were left to be settled when the UK
  data checks moved to the data pipelines, and a later Microcosm build with the
  same gap needed the same explicit acceptance in its pull request. That was
  settled in December 2026: the check moved into Microcosm's UK build as
  `uk_universal_credit_coverage`, measured against the figures the build
  calibrates to, and .py stopped running its own floor, so a certification no
  longer asks for that acceptance.
- **Comparison checks.** The metrics review and the scorecard replay measure a
  candidate against the previous certified pair, and a change of data source
  moves the totals by design, so they were not run for that switch; its pull
  request compares the two sources' weighted totals instead. The other
  qualification checks, reform responsiveness included, were run on the
  national build.
- **Budget-critical inputs: needs review.** `incapacity_benefit_reported` is
  missing from the Microcosm file but was a column of the enhanced FRS. The
  enhanced FRS column carries no values (Incapacity Benefit is closed), so
  both datasets give zero. Accepted by María Juaristi in #685.
- **Reform responsiveness: needs review.** The metrics tool's small-cell rule
  withholds a standard reform's figures, so the check cannot recompute that
  reform's verdict. Accepted by María Juaristi in #685.

**The dense build's input audit (#699).** For the Budget route, the audit of
dense build `microcosm-uk-2024-25-dense-20261019T000432Z-ee5c2dbe`, built
with policyengine-uk 2.132.6 and policyengine-core 3.33.3, measured:

- **83 never-modelled columns**, and **no dropped column** under either
  2.147.2 or 2.151.0. The first version of the audit counted those 83 as
  dropped and refused the build, even against its own build model.
- **16 new defaults under 2.147.2:**
  `additional_residential_property_purchased`,
  `defined_benefit_pension_share`, `directly_held_shares`,
  `early_years_school_start_deferred`, `is_full_year_category_a_director`,
  `local_bus_uncapped_single_fare`, `non_residential_property_purchased`,
  `non_residential_property_secured_debt`,
  `other_residential_property_secured_debt`,
  `pension_annual_allowance_taxable_lump_sum_death_benefits`,
  `pension_contributions_via_salary_sacrifice_pre_2015`, `pip_dl_points`,
  `pip_m_points`, `salary_sacrifice_returned_to_income`,
  `unit_and_investment_trusts`, and `war_widows_pension_reported`.
- **37 new defaults under 2.151.0:** those 16 and 21 more. The 21 include
  the gambling duty inputs, liquid and solid fuel consumption, and bonus
  sacrifice (`pension_contributions_via_bonus_sacrifice`), so area
  breakdowns of those measures use defaults on 2.151.0.
- Another **123 inputs already defaulted under 2.132.6**. They are absent
  under both models, so they are not changes; the first version listed
  them too, giving 139 defaults under 2.147.2 and 160 under 2.151.0.

That build's accepted mismatch recorded a limitation: its VAT predates the
policyengine-uk VAT factor fix (#2187, 2.135.7), and the dashboard holds a
VAT limit.

**Before release manifests.** Countries whose current data release predates
release manifests need a data-producer strategy before they can be updated
through this path; do not hand-edit bundle data releases. The retired
`policyengine-bundles` flow (candidates → generated bundle → archive import)
is preserved read-only in that repo's history; bundles 4.15.x–4.16.x remain
the historical record of earlier certifications.
