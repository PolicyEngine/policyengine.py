# US Microcosm certification runbook

Use this runbook to certify a new national US Microcosm release together with
the shared ACS-local release. State and congressional-district simulations use
the shared ACS-local release through the bundle's regional routes. Read the
[data certification](../skills/data-certification.md) skill first for
validation semantics.

This historical filename is retained so existing links remain valid; the
procedure itself is release-independent.

## When to use

Use this procedure when both release manifests are available in
`policyengine/populace-us` and you know the policyengine-us version to certify.
The bundle selects the national release by default and routes supported
regional runs to the ACS-local release.

## Prerequisites

- A clean worktree branched from current `origin/main`.
- Network access: certification fetches the release manifest and PyPI wheel
  metadata and runs reachability `HEAD` checks against Hugging Face.
- `HUGGING_FACE_TOKEN` (or `HF_TOKEN`) exported — required to regenerate the
  UK TRO in the `--include-tros` step and to run the UK data-release fetch in
  the test suite. The US release repo, `policyengine/populace-us`, is public.

## Step 1 — identify the releases

Choose a listed, non-withdrawn build for each release in the [public release index](https://huggingface.co/datasets/policyengine/populace-us/resolve/main/releases.json).
Use each build's identifier and its publishing commit in the command below.
Use the policyengine-us version that both builds support.

The local-area manifest must declare `dataset_role: non_default_local_area`,
`is_default: false`, no default datasets, and exactly one pinned H5 microdata
artifact.

## Step 2 — certify both releases

```bash
python scripts/bundle.py certify-data --country us --data-producer microcosm \
  --manifest-uri "hf://dataset/policyengine/populace-us@<national-commit>/releases/microcosm-us-2024-national/<national-build>/release_manifest.json" \
  --regional-manifest-uri "hf://dataset/policyengine/populace-us@<local-commit>/releases/microcosm-us-2024-local/<local-build>/release_manifest.json" \
  --model-version "<policyengine-us-version>"
```

This one command:

- rewrites `data_releases.us` in `src/policyengine/data/bundle/manifest.json`
  from the national release manifest (default dataset, per-artifact
  repo/revision/sha256 pins, certified artifact, certification block);
- runs `generate(check=False)`, which re-normalizes `manifest.json` and
  updates `pyproject.toml` **only if the model pins moved**;
- writes the changelog fragment
  `changelog.d/certify-us-<national-build>.changed.md`.

## Step 3 — regenerate TRACE sidecars

The certify step does not touch TRACE sidecars. Regenerate them so they record
the new bundle-manifest SHA-256:

```bash
HUGGING_FACE_TOKEN="$HUGGING_FACE_TOKEN" python scripts/bundle.py generate --include-tros
```

Both country sidecars contain the bundle-manifest hash, so both may change when
the bundle changes. If UK cannot be reached, the run writes a *limited* UK
sidecar; do not commit that degraded output.

## Step 4 — update pinned expectations

Update tests that intentionally pin the outgoing national release, local-area
release, model version, or artifact hashes. Derive every replacement from the
new manifests; do not copy identifiers from this runbook.

If the model version changed, refresh the household snapshots with:

```bash
PE_UPDATE_SNAPSHOTS=1 pytest tests/test_household_calculator_snapshot.py
```

## Step 5 — certify and verify the local-area release

The certification command passes the immutable ACS-local release manifest with
`--regional-manifest-uri`. Confirm all of the following:

- `default_dataset` remains the national Microcosm dataset;
- the local-area artifact appears in `data_releases.us.datasets` with its
  repository type, immutable revision, and SHA-256;
- `region_datasets.national` selects the national artifact;
- `region_datasets.state` and `region_datasets.congressional_district` select
  the shared local-area artifact;
- no derived `states/*.h5` or `districts/*.h5` artifacts are runtime inputs.

```bash
pytest tests/test_certify_data_release.py \
  tests/test_release_manifests.py \
  tests/test_us_regions.py \
  -q
```

## Step 6 — check, format, lint, test

```bash
python scripts/bundle.py check          # must exit 0
make format
make lint
make test                               # needs HUGGING_FACE_TOKEN for UK
```

## Step 7 — inspect and commit the generated changes

The expected diff normally includes the bundle manifest, TRACE sidecars, one
Towncrier fragment, and pinned test expectations. Include package pins and
snapshots only when the certified model version changed. Investigate any other
generated difference before committing it.

## Step 8 — open the PR

Follow [github-prs](../skills/github-prs.md): open/find the issue, put
`Fixes #ISSUE` first, push to the canonical repo, and open a **draft** PR. The
certify step already wrote the changelog fragment, so the changelog check
passes.
