# Microcosm certification runbook

Use this runbook to certify a US or UK Microcosm build, or to certify the
pinned builds for a new model version. Both countries follow the same steps
with the same command. Read the [data certification](../skills/data-certification.md)
skill first for what certification checks and records.

## When to use

- **A new model or core release.** You usually don't need this runbook: on
  Tuesdays and Fridays the `Check model compatibility` workflow chooses the
  newest `policyengine-core`, `policyengine-us` and `policyengine-uk` versions
  that work together, checks them against the builds the bundle pins and opens
  one draft pull request when they pass (see [The scheduled workflow](#the-scheduled-workflow)).
  Run the steps below by hand only to certify a version the workflow didn't,
  or with options it doesn't use.
- **A new Microcosm build.** Microcosm has published a national build, a
  local-area build, or both, and the bundle should pin them.

## Prerequisites

- A clone of `policyengine.py` at current `origin/main`, with the
  environment installed for the country (`uv sync --extra us --extra dev` or
  `--extra uk`). The command makes its own worktree and branch beside the
  clone unless you pass `--in-place`.
- `uv`, network access to Hugging Face and PyPI, and `gh` signed in (for the
  check that no one else is certifying the same build and model, and for the
  pull request).
- For the UK, whose builds are private, `HUGGING_FACE_TOKEN` (or `HF_TOKEN`)
  exported with read access to `policyengine/populace-uk-private`. The US
  repository, `policyengine/populace-us`, is public.
- Free disk for the builds the compatibility check downloads (those not
  made with the model version). Before it downloads anything, the command
  checks for the size of those build folders, as Hugging Face lists their
  files, plus a 5 GB margin (the US local-area file alone is about 10 GB).

## Step 1: name the builds

Microcosm publishes each build in its own folder,
`releases/<release>/<build>/`, and lists every build in the repository's
`releases.json`. Read `releases.json` at `main` to find the build names:

| Country | Repository | National release | Local-area release |
|---|---|---|---|
| US | `policyengine/populace-us` | `microcosm-us-2024-national` | `microcosm-us-2024-local` |
| UK | `policyengine/populace-uk-private` | `microcosm-uk-2024-25-national` | `microcosm-uk-2024-25-dense` |

A build must be listed and must not be withdrawn. Which build is `current`
doesn't matter: a certificate pins one build.

Then choose the model version. `certify-build` defaults to the version the
national build was made with (`built_with_model_package` in its
`release_manifest.json`), and certification moves the bundle's model pin to
whatever version it certifies. Check the pin first
(`packages.policyengine-us` or `packages.policyengine-uk` in
`src/policyengine/data/bundle/manifest.json`): when the bundle already pins a
newer model, for example after a scheduled certification, pass
`--model-version` with that pin, or the certification moves the pin and the
lock back to the older model. This matters most when you replace only the
local-area build.

## Step 2: run the certification

Check the plan first:

```bash
python scripts/bundle.py certify-build --country us \
  --national-build <national build> \
  --local-area-build <local-area build> \
  --dry-run
```

Then run it, pushing the branch and opening a draft pull request:

```bash
python scripts/bundle.py certify-build --country us \
  --national-build <national build> \
  --local-area-build <local-area build> \
  --push --open-pr
```

For the UK, pass `--country uk` and the UK build names. The release names
default to the releases the bundle pins now; pass `--national-release` or
`--local-area-release` when a build is in another release.

The one command:

1. refuses when an open pull request or a branch already certifies these
   builds for this model version (`--skip-writer-check "<why>"` skips that
   check). Its branch is
   `certify/<country>/<national build>/<local-area build>/<model package>-<version>`,
   the name the scheduled workflow uses, without the local-area part when regions
   are routed to no local-area build (`--drop-regional-release`);
2. reads each build from its own folder at the last commit of its
   `release_manifest.json` on `main`, after checking that `releases.json` at
   `main` lists it and has not withdrawn it, and checks the free disk for
   the builds the next step downloads;
3. runs `scripts/bundle.py check-compatibility` for each build whose own
   model is not the version given and, with `--core-version`, for each build
   made on a core other than the one given (see [the compatibility check](../skills/data-certification.md#the-compatibility-check));
4. runs `scripts/bundle.py certify-data` for the national build with the
   chosen regional route, using the check's record as the basis for each
   build the previous step checked;
5. runs `uv lock` and `scripts/release_lock.py`;
6. runs `scripts/bundle.py generate --include-tros`, rewrites the certified
   constants that tests pin, regenerates the household snapshots, then runs
   `scripts/bundle.py check --published-spm --include-tros --strict-tros`;
7. commits on a new branch in a new worktree and writes a pull request body
   that lists every decision left to a reviewer. `--push` pushes the branch
   and `--open-pr` opens a draft pull request. It never merges or releases.

It runs no tests beyond regenerating the snapshots; the pull request's CI runs
them. Never run the full test suite locally for a certification.

### Options

| Option | Use |
|---|---|
| `--country us\|uk` | The country (required). |
| `--national-build BUILD` | The national build to certify (required). |
| `--national-release RELEASE` | The national build's release (default: the bundle's). |
| `--national-data-commit COMMIT` | Read the national build at this commit on `main` (a full 40-character commit) instead of the last commit of its manifest. |
| `--local-area-build BUILD` | Route state, district, constituency and local-authority regions to this local-area build. |
| `--keep-regional-release` | Keep the local-area build the bundle routes to now. |
| `--drop-regional-release` | Route no regions to a local-area build. |
| `--local-area-release RELEASE` | With `--local-area-build`: the build's release (default: the bundle's). |
| `--local-area-data-commit COMMIT` | With `--local-area-build`: read it at this commit on `main` (a full 40-character commit). |
| `--model-version VERSION` | The model version to certify for (default: the national build's own; pass the bundle's pin to keep a newer pin, see Step 1). |
| `--core-version VERSION` | Run the check with this policyengine-core, bind the certificate to it and move the bundle's core pin to it (default: the bundle's pin; see the notes below). |
| `--in-place` | Change this checkout's files, which must have no changes to tracked files; make no worktree, branch or commit, and skip the check for another pull request or branch certifying the same builds and model. Not with `--worktree`, `--push`, `--co-author`, a `--base-ref` other than `origin/main` or a `--pr-base` other than `main`. |
| `--worktree PATH` | The new worktree (default: beside this checkout). |
| `--base-ref REF` | The commit the branch starts from (default: `origin/main`). |
| `--output-dir PATH` | Where the command log, the pull request body, the compatibility check's downloads and, with `--in-place`, the list of changed files go (default: the folder that holds the worktree or checkout). |
| `--check-only national\|local-area` | With `--in-place`: run this build's compatibility check alone, write its result to `<output dir>/national.json` or `<output dir>/local-area.json`, and stop. Changes nothing in the checkout. |
| `--check-results DIR` | Certify on the results `--check-only` wrote for each build, and run no check. A result that is missing, or is for another build or core, is refused. |
| `--skip-writer-check WHY` | Skip the check for another pull request or branch certifying the same builds and model. |
| `--push` / `--open-pr` | Push the branch; open a draft pull request (needs `--push`). |
| `--pr-base BRANCH` | The branch the draft pull request merges into (default: `main`). |
| `--dry-run` | Print the plan only. |
| `--co-author NAME <EMAIL>` | Add a co-author line to the commit (repeatable). |
| `--pr-body-footer TEXT` | A closing line for the pull request body. |

Pass exactly one of `--local-area-build`, `--keep-regional-release` and
`--drop-regional-release`.

When either build is certified on a compatibility record, the certificate
names the core the check ran with (`core_binding: certified`), even without
`--core-version`. The other build's core claims are then checked against
that core, and a core it neither was built with nor claims refuses instead
of warning. After the bundle's core pin moves, `bundle.py check --strict-tros`
refuses such a certificate until the build is certified again with the new
core. Only a certification with no compatibility record for either build and
no `--core-version` follows the pin (`core_binding: bundle_pin`).

The core pin is shared by both countries. When `--core-version` moves it and
the other country's certificate names the core pinned before (`core_binding:
certified`), that country must be certified for the new core in the same
checkout before anything is pushed. The run's strict check then leaves out
only the comparison of that country's certificate with the new pin, it
regenerates no household snapshots (every run of the snapshot tests loads
both countries' models, and loading that country's model would refuse its
certificate on the new core), its output and pull request body name the
country, and `--push` and `--open-pr` are refused. Run it
without them. It prints the full `certify-build --in-place` command for the
other country's pinned builds and model version, with its own `--output-dir`
so the first run's pull request body stays. Commit the first run's changes
if it ran with `--in-place` (a worktree run has committed them), run that
command in the same checkout or worktree, and commit the paths it lists.
That run's strict check and snapshots cover both countries. Push the branch
and open one pull request with both bodies after that. The run that moves
the pin adds "It moves policyengine-core from <old> to <new>." to its
changelog fragment.

## Step 3: review the pull request

The expected diff is:

- `src/policyengine/data/bundle/manifest.json` and the country TRACE
  sidecars (`{country}.trace.tro.jsonld`; both countries' sidecars record the
  bundle manifest's hash, so both may change);
- `src/policyengine/data/compatibility/<country>.json`, when a build was
  certified on the compatibility check's record;
- `pyproject.toml` and `uv.lock`, only when the model or core pin moved;
- one Towncrier fragment under `changelog.d/` for each country certified
  (two in the scheduled workflow's core pull request);
- the certified constants tests pin and the household snapshots.

Investigate any other change before the pull request is marked ready. Check
the decisions the pull request body lists.
Confirm that `region_datasets` routes the national region type to the
national build and the local region types to the local-area build, and that
no derived `states/*.h5` or `districts/*.h5` files are runtime inputs.

Follow [github-prs](../skills/github-prs.md) for the tracking issue and the
`Fixes #ISSUE` first line.

## The scheduled workflow

`.github/workflows/check-model-compatibility.yaml` runs at 06:17 UTC on
Tuesdays and Fridays, and by hand (`workflow_dispatch`). This section
describes runs on `main`; a hand run can also
[work on a pull request's branch](#running-it-on-a-pull-requests-branch). A
hand run sets
`check` to `combined` (the default, as in scheduled runs), `core`, `models` or
`all` (`models` and `core` in one run);
`country` to `both`, `us` or `uk`, which chooses the model checks only (the
combined and core checks always cover both countries); an optional `model_version`, which needs
`check: models` and a single country; and an optional `core_version`,
`us_model_version` and `uk_model_version`, which need `check: core`.

### The combined check

A scheduled run moves core and both country packages together:

- One job takes the newest `policyengine-us` and `policyengine-uk` releases and
  lists the `policyengine-core` versions that both accept, from the newest down
  to the pinned one. The versions each release accepts are the ones its
  `policyengine-core` requirement on PyPI allows.
- It leaves out the versions that the bundle already pins, or whose branch or
  pull request exists, and every core version older than that. When a lookup on
  GitHub fails part-way, the list ends there.
- `scripts/core_approval.py run` then takes each core version in turn, newest
  first. It installs it with `policyengine-uk` from PyPI and runs the test files
  that `policyengine_uk/tests/core_approval_tests.txt` in that release names,
  until one core version passes. A release without that file is not approved on
  any core version. The other dependencies are the
  newest PyPI has. `policyengine-us` ships no such tests, so its version is
  checked only by the build checks below. A run lists the newest 50 core versions
  at most, and starts none after five hours.
- The build checks and the certification below then run once, as a core check on
  those versions. When they fail, the run does not go on to an older core.
- The pull request's body names the newer core versions that were not approved,
  and the tests that failed. When none is approved, the pins stay as they are,
  the run fails and the "policyengine-core compatibility check failed" issue
  names the tests instead, and any core version that was not tried. A core
  version that breaks `policyengine-uk` needs a fixed release of one of them; the
  next scheduled run picks it up. The run does not fail when an older core version
  already has an open pull request for the same country versions. The issue also
  says when no core version is accepted by both country releases.

To see why a core version was not approved, read the "Find the newest core that
passes policyengine-uk's tests" job. To test it again, choose **Re-run all jobs**
on the run's page: **Re-run failed jobs** only reports the same result again. Or
start the workflow with `check: core`, that `core_version`, and the
`us_model_version` and `uk_model_version` it was tried with; without those two,
the run tests the pinned country versions.

### The core and model checks

`check: core` certifies the newest `policyengine-core` release, or the versions
named by hand, for both countries' pinned builds. It runs the same approval
tests on that one core version first. `check: models` certifies each country's
newest release on the pinned core, with a pull request for each country, and
runs no approval tests.

Use `us_model_version` and `uk_model_version` when a country release needs
another core version: one run then moves the core pin and the country pins
together. For example, this run certifies both countries' pinned builds for
three new versions and opens one pull request:

```bash
gh workflow run check-model-compatibility.yaml --repo PolicyEngine/policyengine.py \
  -f check=core \
  -f core_version=<policyengine-core version> \
  -f us_model_version=<policyengine-us version> \
  -f uk_model_version=<policyengine-uk version>
```

A country that is not named keeps its pinned version. To move one country's
version on the pinned core, use `check: models` with `model_version` instead.

- For `check: models`, the planning job picks, for each country, the newest `policyengine-us` or
  `policyengine-uk` release on PyPI (or the version given by hand). It leaves
  a country out when the bundle already pins that version, when any pull
  request (open, closed or merged) has come from the version's branch, or
  when the branch exists without one. The branch names both pinned builds,
  so a version is checked again once a new national or local-area build is
  pinned. A version whose pull request was closed is not checked again
  against the same builds, even after its branch is deleted; a branch pushed
  without a pull request holds the version back until someone opens the pull
  request or deletes the branch. A country that can't be planned fails the
  run, but the other country is still checked.
- For `check: core`, the first job picks the newest `policyengine-core` release
  on PyPI (or the version given by hand). It leaves the core out when the bundle
  already pins that version, or when a pull request or a branch exists for
  `certify/core/policyengine-core-<version>/<digest>`, where the digest is
  the first 12 hexadecimal characters of the SHA-256 of both countries'
  national build, local-area build and model version. So a core version is
  checked again once any of those six pins changes. A country version named by
  hand takes the place of that country's pinned one, in the digest too, and
  the core version is then left out as already pinned only when neither
  country's version moves. As for a model version, a set of versions whose
  pull request was closed is not checked again against the same builds. A
  core version that
  can't be planned fails the run, but the model checks still run.
- Each build is then checked in a job of its own, side by side:
  `scripts/bundle.py certify-build --check-only national` or `local-area`,
  with the version being checked. The jobs run on GitHub's standard runners. The
  US local-area file is too large to load whole there, so its job loads it
  [a part at a time](../skills/data-certification.md). Its log shows each
  part's households, memory, free disk space and time, once when the part is
  written and once when it is loaded, so the log of a lost runner shows how
  far it got. A job that runs out of memory stops only its
  own build's check.
- For each remaining country, a job then runs `certify-build --in-place
  --check-results` on the national and local-area builds the bundle pins, with
  that model version and their checks' results. The checkout holds no GitHub
  token while it runs. A pass then commits the files `certify-build` lists to branch
  `certify/<country>/<national build>/<local-area build>/<model package>-<version>` and opens a
  draft pull request with the body `certify-build` wrote, using the GitHub
  App's token so the pull request's own workflows run. A person reviews and
  merges it as in Step 3. Earlier certification pull requests stay open, so
  any version that passed can still be chosen.
- For the core version, one job certifies on the results of both countries'
  build checks, in one checkout. It runs `certify-build --in-place
  --check-results --core-version <version>` for
  the US with the US model version (or the one named by hand) and builds the
  bundle pins, and commits the result in the checkout without pushing it. It
  then does the same for
  the UK on top of that commit, so the second run starts from a checkout
  with no changes. When the UK certificate names the previous core, the US
  run leaves that comparison to the UK run, whose strict check covers both
  countries (see the notes under Options). Only when both countries pass does it push the branch
  and open one draft pull request, whose body holds both countries'
  `certify-build` bodies. Its title names each package that moves, such as
  "Move policyengine-core to <version> for both countries' pinned builds", or
  "Move policyengine-core to <version> and policyengine-uk to <version> for
  both countries' pinned builds" when a UK version is named too. The body also
  names each country version that moves. A person reviews and merges it as in
  Step 3, for each country.
- A failure opens or comments on the issue "Model compatibility check
  failed: US" (or UK); the next pass closes it, and a cancelled run leaves
  it as it is. A build's check that fails, loses its runner or runs longer
  than 150 minutes counts as a failure, and the issue names the build. To run
  only the failed checks again, choose **Re-run failed jobs** on the run's
  page. The checks that passed keep their results. The certifying jobs run
  again too, and one that already has its pull request does nothing.
- Nothing is certified when `main`'s pins change after the run was planned,
  because that would move them back. The job fails, says which pins changed
  and leaves the issue as it is; start the workflow again.
- A failed core check opens or comments on the issue "policyengine-core
  compatibility check failed", which names the step (the approval tests, a build's check, setup,
  certification, commit or pull request) and the country that failed; the next
  pass closes it, and a cancelled run leaves it as it is.
- One run goes at a time; later runs wait in a queue.

### Running it on a pull request's branch

When a pull request needs a new core or model version, the workflow can make
the certification on that pull request's branch. Start it from the branch,
with **Run workflow > Use workflow from** on GitHub or with `--ref`:

```bash
gh workflow run check-model-compatibility.yaml --repo PolicyEngine/policyengine.py \
  --ref <branch> -f check=core -f core_version=<version>
```

Scheduled runs, and runs started from `main`, work on `main` as described
above. A run started from any other branch differs in these ways:

- It checks out the branch, so the check uses the branch's code and the builds
  and versions the branch pins, apart from the versions a combined check chooses
  and a country version named for a core check.
- It makes one certification: `check: combined`, `check: core`, or
  `check: models` with a single `country`. Anything else fails the planning job, because jobs that run side
  by side can't both push to one branch. For both countries' models, run it
  twice.
- It leaves a version out only when the branch already pins it. A
  `certify/...` branch or pull request for the same version doesn't hold it
  back.
- A pass commits to the branch, as the GitHub App, so the pull request's own
  workflows run. It opens no pull request. `certify-build`'s pull request body,
  with its list of what is left to a person, is in the run's summary.
- It leaves the failure issues alone. A failure shows in the run only.

A run can't start from a tag, or from a protected branch other than `main`,
such as a release branch. The GitHub App can push past a protected branch's
required review, so use a pull request's branch instead.

Merge `main` into the branch first: the run uses the branch's own copy of the
workflow, and a copy from before #846 checks `main` whichever branch it
starts from. Don't push to the branch or delete it while the run is in
progress, or nothing is pushed at the end and the check has to run again.

## Running the steps by hand

`certify-build` runs these commands; run them yourself only to investigate.
Every manifest address names a build's own folder at a commit:

```bash
python scripts/bundle.py check-compatibility --country us \
  --manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-national/<build>/release_manifest.json" \
  --model-version "<policyengine-us version>" \
  --work-dir <folder for downloads> \
  --output national-record.json

python scripts/bundle.py certify-data --country us --data-producer populace \
  --manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-national/<build>/release_manifest.json" \
  --regional-manifest-uri "hf://dataset/policyengine/populace-us@<commit>/releases/microcosm-us-2024-local/<build>/release_manifest.json" \
  --model-version "<policyengine-us version>" \
  --compatibility-record national-record.json \
  --regional-compatibility-record local-area-record.json
```

Leave out `--compatibility-record` when the model is the national build's
own, and `--regional-compatibility-record` when it is the local-area build's
own.
