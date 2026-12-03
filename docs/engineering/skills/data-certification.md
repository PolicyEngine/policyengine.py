# Data certification

Use this skill when certifying a country data release for `policyengine.py`,
or reviewing a certification change.

## What certification is

A data release is published on Hugging Face with a release manifest: per-
artifact repo/revision/sha256 pins, build provenance, compatibility claims,
and region dataset templates. Certification asserts that *this*
`policyengine.py` release, with the model package pinned in
`pyproject.toml`, serves that data release — and the assertion is only made
good by the test suite passing on the exact pinned pair.

There is no intermediate bundle repo. The `data_releases.{country}` entry in
`src/policyengine/data/bundle/manifest.json` is derived directly from the data
release manifest.

## Certifying a release

Open the work on a fresh branch from current `main` (use a clean worktree if
the checkout is dirty).

```bash
python scripts/bundle.py certify-data --country uk --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-uk-private@<cut-tag>/releases/<release-id>/release_manifest.json"
```

Pin the cut tag (`@<cut-tag>`), never `main`: each cut of a Microcosm release
line rewrites that line's `releases/<release-id>/` directory, for example
`releases/microcosm-uk-2024-25-national/`. Microcosm records the line name as
`build.build_id` on every cut and the cut in `build.cut_tag`; certification
uses the cut tag as the build id (`data_releases.<country>.version`, the
certification's `data_build_id` and the changelog fragment name), so two cuts
of one line never look identical.

### Builds in their own release folders

Once Microcosm publishes each build in its own folder,
`releases/<release>/<build>/`, a build is never changed after publishing and
gets no Hugging Face tag. The repository's root `releases.json` records which
build of each release is current. That build's `release_manifest.json` names
its `release` and `build` as strings, for example
`microcosm-uk-2024-25-national` and
`uk-frs-calibration-attempt-20261019T083323Z-6cba5d71`. Certify the build from
its own folder, at the commit that published it:

```bash
python scripts/bundle.py certify-data --country uk --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-uk-private@<commit>/releases/<release>/<build>/release_manifest.json"
```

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

Manifests published before this layout, whose `build` is an object, are
certified as described above, but only from a repository that has no
`releases.json` at `main`. A repository is read in one layout: once it has
`releases.json`, a tagged manifest (primary or `--regional-manifest-uri`) is
refused, and the build is certified from its own folder instead. Only Hugging
Face's 404 for `releases.json` means the repository has none; a 404 whose
error code is `RepoNotFound` or `RevisionNotFound`, or any other failure,
refuses certification rather than being taken for a tagged repository.

### UK constituency and local-authority regions

UK constituency and local-authority regions row-filter the dataset a regional
release routes them to (`region_datasets.constituency` and
`region_datasets.local_authority`), and the national dataset when nothing is
routed. policyengine-sim-api accepts a UK default without area codes
(`constituency_code_oa`, `la_code_oa`) only when both are routed. Certify a
Microcosm national release with one of:

- **A Microcosm local-area release (ship together).** The release declares
  `dataset_role: non_default_local_area`, as for the US below.

  ```bash
  python scripts/bundle.py certify-data --country uk --data-producer populace \
    --manifest-uri "hf://dataset/policyengine/populace-uk-private@<national-cut-tag>/releases/microcosm-uk-2024-25-national/release_manifest.json" \
    --regional-manifest-uri "hf://dataset/policyengine/populace-uk-private@<local-cut-tag>/releases/<local-release-id>/release_manifest.json" \
    --model-version "<policyengine-uk-version>"
  ```

  This records `regional_release_kind: local_area`, and the default UK region
  registry then includes all 650 constituencies and 361 local authorities.

- **The enhanced FRS (national first).** When the national release is ready
  before a local one, route the area regions to a certified policyengine-uk-data
  release whose households carry area codes:

  ```bash
  python scripts/bundle.py certify-data --country uk --data-producer populace \
    --manifest-uri "hf://dataset/policyengine/populace-uk-private@<national-cut-tag>/releases/microcosm-uk-2024-25-national/release_manifest.json" \
    --regional-manifest-uri "hf://model/policyengine/policyengine-uk-data-private@<revision>/releases/<version>/release_manifest.json" \
    --regional-release-kind area_coded_national \
    --model-version "<policyengine-uk-version>"
  ```

  Certification carries that release's national dataset
  (`enhanced_frs_2024_25`) and its `weights` artifacts (the constituency and
  local-authority matrices and `local_geography_weights`) at their own repo
  and revision, records `regional_release_kind: area_coded_national`, and
  leaves area regions out of the default registry: the API keeps serving them
  from the matrices. The enhanced FRS release must itself claim the pinned
  policyengine-uk version (built with it or listed in
  `compatible_model_packages`); otherwise policyengine-uk-data must publish a
  claim first. Its `frs_2024_25` is not carried, so keep it loadable with a
  `dataset_overlays.uk` entry.

- **An older local-area release, on an accepted mismatch.** When the national
  cut moves to a new policyengine-uk before a local-area cut on that version
  exists, a reviewer can accept retaining the older regional route. A reason
  and a byte-bound input-surface audit are both required. First audit the
  actual local H5 with the exact target model installed. The audit also needs
  `uv` and access to PyPI (see below):

  ```bash
  .venv/bin/python scripts/audit_regional_input_surface.py \
    --regional-manifest-uri "<the routed local-area release_manifest.json URI>" \
    --artifact "microcosm_uk_2024_25_dense=/local/dense.h5" \
    --model-version 2.147.2 \
    --audited-by "<reviewer>" \
    --limitation "the dense cut's VAT predates the policyengine-uk VAT factor fix (#2187, 2.135.7); the dashboard holds a VAT limit" \
    --output regional-input-surface.json

  .venv/bin/python scripts/bundle.py certify-data --country uk --data-producer populace \
    --manifest-uri "hf://dataset/policyengine/populace-uk-private@<national-cut-tag>/releases/microcosm-uk-2024-25-national/release_manifest.json" \
    --regional-manifest-uri "<the routed local-area release_manifest.json URI>" \
    --accept-regional-model-mismatch "<who accepted it and why>" \
    --regional-input-surface-evidence regional-input-surface.json \
    --model-version 2.147.2
  ```

  The audit compares the entity-table columns the H5 actually stores, in each
  period, with two models: the build model and core the regional manifest
  records (`build.built_with_model_package` and
  `build.built_with_core_package`), and the target. As in Microcosm #1348's
  `tools/certify_uk_cut_in_policyengine_py.py`, the build model is the
  baseline:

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
  https://pypi.org/simple --exclude-newer <build.built_at> --with
  policyengine-uk==<build> --with policyengine-core==<core>` environment, so
  it needs `uv` and access to PyPI. `--isolated` makes the environment fresh:
  without it, uv reuses an environment that already meets both pins, such as
  a `.venv` in the working directory, and neither the index nor the cutoff
  applies. `--exclude-newer` is the manifest's build time, so the build
  model's other dependencies resolve as they did then, and every `UV_*`
  setting except the cache, Python-install and connection ones is removed. A
  regional manifest that does not record both build versions has no
  baseline, and one without `build.built_at` cannot be read as of its build;
  the audit refuses both. The evidence binds the regional release identity,
  original manifest bytes, actual H5 bytes, both build versions and the exact
  target model version, and keeps both models' full variable and input lists.

  Certification does not trust those lists. It reads the target model in
  process, so the environment that runs `certify-data` must have the target
  policyengine-uk installed, as the audit's does, and reads the build model
  again with `uv`; any list or input alias that differs refuses. Only the
  stored columns rest on the auditor's word: they cannot be re-read without
  the H5, and the evidence binds them to its SHA-256. The record says so,
  with `stored_columns: auditor_attested`. Certification then
  recomputes all three lists and refuses missing or mismatched evidence,
  including evidence without `schema_version: 2`, from before the comparison
  was relative to the build model. It records the never-modelled columns,
  every defaulted input and the free-text limitations in the validated
  `regional_certification`, and adds one limitation naming the defaulted
  inputs; the bundle hash binds that record.

  The policyengine-uk 2.147.2 dataset loaders silently skip columns absent
  from the model's variables: both the
  [generic dataset loader](https://github.com/PolicyEngine/policyengine-uk/blob/fe0b99a36bd309a722b19937345e34290cb6dd73/policyengine_uk/simulation.py#L1113-L1127)
  and the
  [UK multi-year loader](https://github.com/PolicyEngine/policyengine-uk/blob/fe0b99a36bd309a722b19937345e34290cb6dd73/policyengine_uk/simulation.py#L1186-L1196)
  use `continue` without warning. A removed or renamed input can therefore
  disappear silently at runtime; the audit must catch that column loss before
  certification.

  The national certificate never widens. Area status remains `uncertified`:
  the certificate still covers the national dataset only (#685). TRACE
  carries the whole regional record, evidence included, separately from the
  national certification. An area run's execution receipt carries a summary
  of it (both model versions, the reason, the three lists and the
  limitations) and `record_sha256`, the digest of the whole record; check it
  with `verify_regional_certification`. A national receipt carries none: its
  `certificate_sha256` already digests the record. The flag applies to UK and
  US local-area releases (see [US](#us) for the US audit); an empty or
  invisible reason, a release that already covers the target model, or a
  missing regional release refuses.
  The regional core checks still apply. Re-certifying with
  `--drop-regional-release` removes the regional record, routes and artifact.

  For the Budget route, the audit of dense cut
  `microcosm-uk-2024-25-dense-20261019T000432Z-ee5c2dbe`, built with
  policyengine-uk 2.132.6 and policyengine-core 3.33.3, measured in #699:

  - **83 never-modelled columns**, and **no dropped column** under either
    2.147.2 or 2.151.0. The first version of this audit counted those 83 as
    dropped and refused the cut, even against its own build model.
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
    breakdowns of those measures use defaults on 2.151.0. Certification
    names every defaulted input in the limitations.
  - Another **123 inputs already defaulted under 2.132.6**. They are absent
    under both models, so they are not changes; the first version listed
    them too, giving 139 defaults under 2.147.2 and 160 under 2.151.0.

  Record the pre-fix VAT limitation shown above for this dense cut.

  After the receipt schema changes, refresh the Budget dashboard's vendored
  `tests/fixtures/w4/execution_receipt.v1.schema.json` from
  `src/policyengine/data/schemas/execution_receipt.v1.schema.json`.

Either way, certification checks that the regional release serves the pinned
model by its own build, its compatibility claims or a
`--regional-compatibility-record` (a `--qualified-pair-id` names the primary
release only), checks its core claims as for the primary release
(below; a `--regional-compatibility-record` names the core it ran instead),
and HEAD-checks every artifact it carries.

### Certifying a build for a newer model with a compatibility check

A build can be certified for a model version it was not built with, and that
no publisher claim covers, by checking it against that version:

```bash
python scripts/bundle.py check-compatibility --country uk \
  --manifest-uri "hf://dataset/<repo_id>@<revision>/releases/<release>/<build>/release_manifest.json" \
  --model-version <model version> \
  --work-dir <local folder> --output <record.json>
```

Run it from a checkout of this repository, with a Hugging Face token that can
read the build in `HUGGING_FACE_TOKEN` or `HF_TOKEN`. One run checks one
build, UK or US. It refuses a build whose model is the version given (certify
that on `built_with_model_package`), downloads the model's PyPI wheel and each
microdata H5 file and checks their SHA-256s, refuses a file that stores a
column the build's model defines and the given version does not, and runs a
2,000-household sample of each file through .py under exactly that wheel and
core (the bundle's pin, or `--core-version`). Every headline variable must
have a finite, positive weighted total. A pass writes a record to `--output`
that names the build by the SHA-256 of its `release_manifest.json` and the
model by its wheel's SHA-256.

Certify with the record (`--regional-compatibility-record` for the regional
release):

```bash
python scripts/bundle.py certify-data --country uk --data-producer populace \
  --manifest-uri "<the same URI>" --model-version <model version> \
  --compatibility-record <record.json>
```

The basis is `compatibility_checked_exact_pair`. The certificate names the
core, and certification stores the record in
`src/policyengine/data/compatibility/<country>.json`; commit that file with
the bundle. Certification refuses a record for other manifest bytes, another
build, model, wheel or core, and a record given with `--qualified-pair-id`. At
load, a model accepts the certificate only when that file holds a matching
record for the running model and core.

### The core

The bundle has one core pin, `packages.policyengine-core`, shared by every
country. A certificate says how it covers it:

- **`core_binding: bundle_pin` (the default, no `--core-version`).** The
  certificate names no core and certifies whatever core the bundle pins, so
  the pin can move with another country without re-certifying this one.
  Certification checks the pin against each release's build-time core and
  core claims, and warns, without refusing, when the pin is outside them.
  `bundle.py check --include-tros --strict-tros` warns the same way when the
  pin later moves outside the claims. Receipts then certify the pin without
  the release's claim; the warning, the certificate and its TRO say so.
- **`core_binding: certified` (`--core-version`).** The certificate names the
  core (`certified_for_core_version`). Certification refuses a core that a
  release neither was built with nor claims, unless a qualified exact pair or
  a compatibility check's record ran it, and the strict check refuses a
  pin that differs from the named core, so moving the core needs a
  re-certification first. A qualified exact pair and a compatibility check's
  record always bind their core.

Use the default unless a release must not run on any other core.

### Re-certifying a routed bundle

Certification rewrites `data_releases.<country>` from the manifests it is
given. While the bundle routes regions (`regional_source_manifest_uri` is set),
a run without `--regional-manifest-uri` is refused; pass the current regional
release again (or its replacement), or `--drop-regional-release` to remove the
routing on purpose. The two flags cannot be combined.

An overlay may never shadow a certified dataset name, so certification removes
any `dataset_overlays.<country>` entry whose name the new release certifies. A
rollback to policyengine-uk-data with `--drop-regional-release`, for example,
removes the enhanced FRS overlays. `bundle.py check` refuses a bundle with an
overlay that shadows a certified name.

Removed overlays do not come back by themselves. Certification warns about
every dataset name that stops resolving. After a certification that stops
certifying a name that must stay loadable (rolling forward after a rollback,
or a ship-together run after a national-first one), re-add its overlay from
the previous bundle, as #685 did for `enhanced_frs_2024_25`, `frs_2024_25` and
their `_tiny` files.

### US

For US Microcosm certification, certify the Microcosm release manifests
directly. `policyengine/populace-us` publishes each build in its own release
folder (it has `releases.json`), so give each manifest's folder at the commit
that published it:

```bash
python scripts/bundle.py certify-data --country us --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-national/<build>/release_manifest.json" \
  --regional-manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-local/<build>/release_manifest.json" \
  --model-version "<policyengine-us-version>"
```

US state and congressional-district regions are row filters over one shared,
certified ACS-local Microcosm dataset. Its release manifest must declare
`dataset_role: non_default_local_area`, `is_default: false`, no default
datasets, and exactly one pinned H5 microdata artifact. Certification writes
each dataset's path in its build folder:

```json
"region_datasets": {
  "national": {"path_template": "releases/microcosm-us-2024-national/<build>/populace_us_2024.h5"},
  "state": {"path_template": "releases/microcosm-us-2024-local/<build>/populace_us_2024_acs_local.h5"},
  "congressional_district": {"path_template": "releases/microcosm-us-2024-local/<build>/populace_us_2024_acs_local.h5"}
}
```

The ACS-local artifact is a second entry in `data_releases.us.datasets`; it is
not a dataset overlay and it never replaces the national `default_dataset`.

If the Microcosm release publishes derived `states/*.h5` or `districts/*.h5`
files for compatibility checks, certification omits them from the runtime
bundle. The country-wide default and ACS-local dataset are each single shared
files; region registries select one and then filter its rows.

**An older ACS-local release, on an accepted mismatch.** When the bundle
moves to a policyengine-us the ACS-local release was neither built with nor
claims, route it on an accepted mismatch as for the UK: audit the H5 with the
exact target installed, then certify with the reason and the evidence.

```bash
.venv/bin/python scripts/audit_regional_input_surface.py \
  --regional-manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-local/<build>/release_manifest.json" \
  --artifact "populace_us_2024_acs_local=/local/populace_us_2024_acs_local.h5" \
  --model-version "<policyengine-us-version>" \
  --audited-by "<reviewer>" \
  --limitation "<what the build model and the target differ in>" \
  --output regional-input-surface.json

.venv/bin/python scripts/bundle.py certify-data --country us --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-national/<build>/release_manifest.json" \
  --regional-manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-local/<build>/release_manifest.json" \
  --accept-regional-model-mismatch "<who accepted it and why>" \
  --regional-input-surface-evidence regional-input-surface.json \
  --model-version "<policyengine-us-version>"
```

The audit, the comparison and the record are the UK's (see the accepted
mismatch under [UK constituency and local-authority regions](#uk-constituency-and-local-authority-regions)),
with three US differences:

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

.py writes execution receipts for UK results only, so a US run carries no
per-run record of the exception. The record is `data_releases.us.regional_certification`
in the bundle manifest, its evidence included, and the US TRO, which carries
it separately from the national certification. The national certificate
itself does not change.

The script fetches and validates the manifest (every artifact must carry a
revision pin; the certified dataset must be reachable), writes the canonical
bundle manifest, exact-pins the country model package in that same manifest,
regenerates derived bundle metadata, and writes a Towncrier changelog fragment.

Private data (UK) requires `HUGGING_FACE_TOKEN` or `HF_TOKEN`.

After running:

- run `python scripts/bundle.py check`,
- run the full test suite — snapshot drift from a model bump is refreshed
  with `PE_UPDATE_SNAPSHOTS=1 pytest tests/test_household_calculator_snapshot.py`,
- commit `src/policyengine/data/bundle/manifest.json`, `pyproject.toml`, the
  Towncrier fragment, and any regenerated TRO sidecars together.

A certification PR should normally change only:

- `src/policyengine/data/bundle/manifest.json` (+ `{country}.trace.tro.jsonld`)
- `pyproject.toml`
- one Towncrier fragment under `changelog.d/`
- test constants/snapshots that pin certified versions

## Validation semantics

Hard failures (certification refuses): missing national default dataset,
default dataset absent from artifacts, any artifact without a revision pin,
unreachable certified dataset, missing required supplemental release files
(for example Microcosm-US `us_source_coverage.json`), a malformed shared
local-area release, area-coded national release or legacy per-state artifacts
when `--regional-manifest-uri` is used, a regional release that does not serve
the pinned model version, an unreachable regional artifact, a re-certification
that would silently drop regional routing, unknown country.

Certification gate: the model version must either exactly match the
build-time model (`compatibility_basis: built_with_model_package`) or be
covered by the publisher's `compatible_model_packages` claim
(`compatibility_basis: legacy_compatible_model_package`, recorded with a
warning — the publisher's claim is made good only by this repo's test
suite passing on the pinned pair). Neither basis means certification is
refused: a new data build or a published compatibility claim is required.

Warnings (recorded, not blocking): artifacts without sha256, and the
publisher-claim basis above.

## Acceptance evidence for a UK default switch

A PR that changes the UK default dataset carries, besides the UK candidate
qualification gates, the Universal Credit coverage floor from #491: benefit
units with Universal Credit and Universal Credit spend in Great Britain within
10% of DWP's and the OBR's figures.

```bash
python scripts/check_uk_uc_floor.py --dataset <candidate .h5 or bundle dataset name> \
  --year 2025 --output uc_floor.json
```

The benchmarks and their sources are in
`src/policyengine/data/qualification/uk_uc_floor.json`. The receipt holds
weighted national totals only.

Before quoting any other figure from UK data in a PR, apply the UKDS output
rules: no unit-record values, no cells under 10 unweighted cases, no
differencing.

**Recorded exceptions (policyengine.py#685, October 2026).**

- **UC floor.** The Microcosm UK national cut
  `microcosm-uk-2024-25-national-20261019T083323Z-6cba5d71` became the default
  with benefit units at 0.897 of the floor's 6.7m benchmark; spend passed at
  0.959. The floor's benchmarks are not the figures Microcosm calibrates to
  (DWP Stat-Xplore's 6.2m households on Universal Credit in payment, and its own
  OBR spend line). Their definitions are to be settled when the UK data checks
  move to the data pipelines. Until then, a later Microcosm cut with the same
  gap needs the same explicit acceptance in its pull request, recorded here.
- **Comparison gates.** The metrics review and the scorecard replay measure a
  candidate against the previous certified pair, and a change of data line
  moves the totals by design, so they were not run for that switch; its pull
  request compares the two lines' weighted totals instead. The other gates,
  reform responsiveness included, were run on the national cut.
- **Budget-critical inputs: needs review.** `incapacity_benefit_reported` is
  missing from the Microcosm file but was a column of the enhanced FRS. The
  enhanced FRS column carries no values (Incapacity Benefit is closed), so
  both datasets give zero. Accepted by María Juaristi in #685.
- **Reform responsiveness: needs review.** The metrics tool's small-cell rule
  withholds a standard reform's figures, so the gate cannot recompute that
  reform's verdict. Accepted by María Juaristi in #685.

## Release runbooks

Concrete, fill-in-the-id runbooks that replay a specific certification live
under `docs/engineering/runbooks/`. See
`runbooks/build-m-us-populace-certification.md` for the reusable US national
and local-area certification procedure. The historical filename is retained
so existing links remain valid.

## Legacy paths

Do not hand-edit bundle data releases for normal updates. Countries whose
current data release predates release manifests need a data-producer strategy
before they can be updated through this path.

The retired `policyengine-bundles` flow (candidates → generated bundle →
archive import) is preserved read-only in that repo's history; bundles
4.15.x–4.16.x remain the historical record of earlier certifications.
