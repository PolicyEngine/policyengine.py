## [6.31.7] - 2027-01-01

### Fixed

- README install commands now name the country models, and its UK example loads the release's default data.


## [6.31.6] - 2026-12-27

### Changed

- The scheduled compatibility check now moves policyengine-core, policyengine-us and policyengine-uk together: it takes the newest release of each country package and the newest core version that both accept and that passes policyengine-uk's core approval tests, certifies them, and opens one pull request for all three.


## [6.31.5] - 2026-12-26

### Changed

- The UK Budget reform contract and the guides name National Insurance rates and thresholds by their scale paths.


## [6.31.4] - 2026-12-23

### Fixed

- Update litellm to 1.103.1 and refresh twelve other locked dependencies to releases that fix known security issues.


## [6.31.3] - 2026-12-23

### Fixed

- The US income distribution example counts households with `COUNT` instead of summing `household_weight`, which `Aggregate` weighted a second time. The output docs and agent guides use the variable and filter names that `Aggregate` accepts, and the docs explain how `relative_change_geq` treats a negative baseline.


## [6.31.2] - 2026-12-23

### Changed

- Certify the UK populace data release `uk-frs-calibration-attempt-20261219T200441Z-ec078bb0` (microcosm_uk_2024_25, policyengine-uk 3.11.1) into the PolicyEngine bundle manifest.
- Certify the US populace data release `populace-us-2024-3b3de63-5f8ee819d241-20261216T170247Z` (microcosm_us_2024, policyengine-us 2.230.2) into the PolicyEngine bundle manifest. It moves policyengine-core from 3.43.0 to 3.49.22.
- Tests read the pinned policyengine-core version from `pyproject.toml`, so moving it no longer needs hand edits to them.


## [6.31.1] - 2026-12-22

### Fixed

- SUM in `Aggregate` and `ChangeAggregate` divides a group's value equally among its members when it maps the value to another entity, instead of copying the full value to every unit. A filtered SUM adds the shares of the units that pass. MEAN, COUNT and filters keep full values. Both classes can now map a variable other than an ID to people when the person table has a column of the same name, such as the UK's `universal_credit`.


## [6.31.0] - 2026-12-22

### Added

- Each `Parameter` now has `period`: the period its value is for, such as "year" or "month", as written in the parameter's own `period` metadata in the country package, including metadata copied down from a node marked `propagate_metadata_to_children`. It is `None` when the parameter's metadata has no `period`, even if a node or scale above it states one.


## [6.30.0] - 2026-12-22

### Added

- Add an opt-in New Zealand Axiom pilot that reads Microcosm-NZ HDF5 inputs, runs selected `rulespec-nz` modules for an April–March tax year, and returns weighted in-memory results with input and runtime provenance.


## [6.29.0] - 2026-12-22

### Added

- The `Check model compatibility` workflow can move `policyengine-core`, `policyengine-us` and `policyengine-uk` in one run: a run started by hand with `check: core` takes an optional version of each country package.


## [6.28.9] - 2026-12-21

### Changed

- Certify the US populace data release `populace-us-2024-3b3de63-5f8ee819d241-20261216T170247Z` (microcosm_us_2024, policyengine-us 2.230.2) into the PolicyEngine bundle manifest.
- policyengine-us is pinned at 2.230.2, and the two pinned US builds are certified for it. Social Security benefit reforms (the settings under `gov.contrib.ssa`) now change the benefits stored in a dataset; before, a dataset run ignored them.


## [6.28.8] - 2026-12-21

### Changed

- The compatibility check loads a data file over 1.5 GB a part at a time, so the US local-area build can be checked on a standard GitHub runner with every household still loaded. The compatibility workflow checks each data build in a job of its own, so a check that runs out of memory no longer stops the others or the failure report. `scripts/bundle.py certify-build` takes `--check-only` to run one build's check and `--check-results` to certify on finished checks.


## [6.28.7] - 2026-12-21

### Changed

- The compatibility workflow can be started by hand from a pull request's branch. It then checks that branch's code and pins, and commits the certification to the branch instead of opening a pull request against `main`. Scheduled runs and runs from `main` are unchanged.


## [6.28.6] - 2026-12-21

### Changed

- Certify the UK populace data release `uk-frs-calibration-attempt-20261219T200441Z-ec078bb0` (microcosm_uk_2024_25, policyengine-uk 3.0.1) into the PolicyEngine bundle manifest.


## [6.28.5] - 2026-12-18

### Changed

- Certify the US populace data release `populace-us-2024-3b3de63-5f8ee819d241-20261216T170247Z` (microcosm_us_2024, policyengine-us 2.145.3) into the PolicyEngine bundle manifest. Build O's SPM independence list stays loadable as `dataset_overlays.us.source_spm_person_independence`, and the new local-area build is registered for the ACS household-population SPM scope.
- US flat files follow policyengine-us 2.145.3. Preparation checks the new parent ID inputs as person IDs and writes Social Security worker IDs as text that matches the model's person IDs. State assignment keeps supplied Social Security benefits, which the model stores as reported amounts, and ignores a supplied `social_security` total. The state-assignment audit keeps ten new fixed observations and drops five that no longer qualify.


## [6.28.4] - 2026-12-18

### Changed

- The US budgetary impact (`calculate_budgetary_impact`, and `budgetary_impact` in `economic_impact_analysis`) now counts the change in federal employer payroll tax (employer Social Security, Medicare and federal unemployment tax) in `total` and `federal`, so `unattributed` is unchanged. Figures differ from earlier versions for reforms that change that tax, directly or through earnings, for example under a labour supply response. `configure_budgetary_impact_variables` asks for the three taxes as person-level outputs. State and local employer payroll taxes are still not counted.


## [6.28.3] - 2026-12-15

### Fixed

- The README dataset example now includes the required `description`. The README and the UK income band, UK policy change and US simulation speed examples no longer reload datasets after constructing them from a file path.


## [6.28.2] - 2026-12-14

### Changed

- The Tuesday and Friday model compatibility workflow no longer uploads result files, which nothing read.


## [6.28.1] - 2026-12-14

### Fixed

- `map_to_entity` now matches large integer IDs exactly, whether they're stored as whole numbers, floating point or categories, and a missing ID matches nothing. Dividing a group's value between people no longer divides the people's own columns, such as age. IDs of different kinds, such as text against numbers, always raise an error; some used to match nobody.


## [6.28.0] - 2026-12-13

### Added

- Compare verified run artifacts and ordered entity IDs across two runs, reporting missing evidence separately from changes.


## [6.27.2] - 2026-12-13

### Fixed

- Two household `axes` that set the same variable, period and person (or other entity) now raise an error that names both. Before, one was silently ignored. An axis with an empty `period` now varies the year being calculated, not the model's default year.


## [6.27.1] - 2026-12-12

### Changed

- Test how the UK model calculates the labour supply response when a dynamic sets elasticities after a policy modifier reads household net income.

### Fixed

- `LRUCache.add` now replaces the value for an existing key and marks that key as most recently used.
- The survey-weighted Gini now preserves gaps between adjacent integer incomes above `2**53`, avoids integer weight overflow and computes float32 weight fractions at float64 precision.
- `map_to_entity` now keeps each row’s weight when you map an entity to itself with `values` or select columns.


## [6.27.0] - 2026-12-12

### Added

- The twice-weekly compatibility workflow checks each new policyengine-core release against both countries' pinned Microcosm builds and model versions, and opens one draft pull request moving the core pin when both pass.


## [6.26.0] - 2026-12-11

### Removed

- `certify-build` no longer runs the UK Universal Credit coverage check, and the check's module (`policyengine.provenance.uk_uc_floor`), script (`scripts/check_uk_uc_floor.py`) and benchmarks are removed: Microcosm's UK build check `uk_universal_credit_coverage` (in builds made since microcosm#1880) measures the same two totals, with the policyengine-uk version the build was made with, against the figures the build calibrates to and refuses a failing build.


## [6.25.2] - 2026-12-11

### Changed

- Pin policyengine-core 3.43.0, which carries core 3.37's faster calculations: plain arrays inside formulas, and parameter children built when first read. With it, pin policyengine-us 2.2.3 and policyengine-uk 3.0.1, both of which require core 3.43.0 or later. Each country's national and local-area data builds pass a compatibility check with the exact model wheel on core 3.43.0, and their certificates now name that core, so loading the US or UK model with any other model or core version raises an error, even when the data release manifest can't be fetched. In the certified UK data, 14 inputs added to policyengine-uk since 2.180.0 take their default values. From policyengine-uk 3.0.0, building a simulation from a UK dataset raises an error when its identifier columns are malformed or differ between years. The legacy SPM model override, the SPM declarations and the legacy input renames now also reach a reform's current-law copy, which core 3.41 and later build only when it is first read.


## [6.25.1] - 2026-12-11

### Changed

- Certify the UK populace data release `uk-frs-calibration-attempt-20261211T015746Z-e735f9c8` (microcosm_uk_2024_25, policyengine-uk 2.180.0) into the PolicyEngine bundle manifest.

### Fixed

- UK year files and region-scoped UK runs now keep policyengine-uk's ISA income contract with their tables, so policyengine-uk no longer takes ISA interest out of savings interest a second time when it runs a year file. `load_datasets()` refuses year files written without the contract and `ensure_datasets()` writes them again. The refusal names each missing contract and the year of the tables it covers.


## [6.25.0] - 2026-12-09

### Added

- Add `pe.us.prepare_flat_file` to validate person-level inputs and `pe.us.flat_file_microsimulation` to simulate them in an assigned state or in their recorded states. State assignment clears recorded residence inputs and calculated outcomes such as `eitc`. It keeps audited provider areas, source IDs and roles, and reported values whose bundled formulas pass through, add or subtract fixed pure inputs without reading state or policy parameters. Under state assignment, it refuses a run when the run or baseline policy neutralizes or abolishes a retained formula-backed override or an audited input it is built from, or changes the formula or a compared definition field of either. Both geography modes refuse policies that neutralize or abolish variables needed for state resolution or file structure, or pre-response inputs that preparation writes. Reform comparisons use the starting policy as the baseline and both arms receive the same normalized pre-response inputs. Include a simulated instruments recipe.

### Changed

- The pull-request and push-to-main Test jobs may run for 210 minutes instead of 150. On Python 3.11 they now take 120 to 148 minutes, and a Python 3.14 job was cancelled at 150 minutes, 90% through its tests with none failing.


## [6.24.0] - 2026-12-08

### Added

- Add `microcosm_us_2024` and `microcosm_us_2024_acs_local` alongside the existing `populace_` US dataset selectors, with exact bundle keys taking precedence. Accept `--data-producer microcosm` as an alias for `populace` in the release certification CLI. Recertification warns when a previously resolvable selector stops resolving, including either US alias spelling.


## [6.23.1] - 2026-12-08

### Fixed

- Assign quantile groups using exact cumulative weights derived from the stored binary floating-point values. Household grouping uses the finite survey weight and household size factors before their product is rounded for reporting. Tie blocks ending at a cutoff stay in that group, and cumulative weight sums cannot overflow during group assignment. Computed grouping requires a positive total effective weight across all rows and, when finite rankings exist, across the finite rankings. For households, these checks use the rounded product. Decile impact means handle extreme finite weights and incomes, and out-of-range counts and changes raise errors. Intra-decile proportions use exact weight sums when floating-point sums risk overflow or a category with positive weight has a computed share below the smallest normal float. Income changes that overflow to negative infinity count toward the share losing more than 5%.
- Keep maintenance-script imports from changing `sys.path` or `os.environ` after PolicyEngine loads, preserving the test suite's installed metadata lookup. Bundle commands select their own checkout's helpers and runtime, restore temporary import settings, and let the certification snapshot subprocess load the country models. The import guard also checks that `certify_data_release.py` leaves the interpreter unchanged when it first loads PolicyEngine with country imports enabled.
- Group-to-group `map_to_entity(how="divide")` divides each source value by its member count and sums the resulting shares by target group. Target totals can round or overflow. A $100 tax unit whose two members share one household now contributes $100 to that household instead of $50.


## [6.23.0] - 2026-12-07

### Removed

- The UK qualification pipeline that the removed `certify-uk-release.yaml` ran is gone: `scripts/check_uk_candidate.py`, the replay probe, the UK candidate, qualification and ledger modules, `.github/qualification-ledger.sh`, the data files and scorecard receipt and status schemas only it read, and their tests. The `qualified_exact_pair` basis and `certify-data --qualified-pair-id` go with it, and a model refuses to load a bundle whose certificate names that basis. `scripts/release_consumers.py` now builds the release dispatch and the scorecard's replay request itself; both are unchanged.


## [6.22.2] - 2026-12-04

### Changed

- The certification docs describe certifying a US or UK Microcosm build from its own folder with `scripts/bundle.py certify-build`, the compatibility check and the Tuesday and Friday compatibility workflow. The US certification runbook becomes `docs/engineering/runbooks/microcosm-certification.md` for both countries, and tagged addresses and policyengine-uk-data steps remain only as history.


## [6.22.1] - 2026-12-04

### Changed

- On Tuesdays and Fridays, and by hand for a named version, a workflow now checks each country's newest model release against the Microcosm builds the bundle pins and opens a draft certification pull request when it passes. It replaces `certify-uk-release.yaml`, which checked policyengine-uk wheels only against policyengine-uk-data releases.


## [6.22.0] - 2026-12-04

### Added

- `python scripts/bundle.py check-compatibility` checks one UK or US Microcosm build against one model version, from a checkout. It runs `certify-data`'s metadata checks, downloads the model's PyPI wheel and each microdata H5 file and checks their SHA-256s, refuses a file that stores a column the build's model defines and the new model does not, and runs a deterministic 2,000-household sample of each file through .py under exactly that wheel and core, requiring finite, positive weighted totals for the headline variables. A pass writes a record naming the build by the SHA-256 of its `release_manifest.json` and the model by its wheel's SHA-256. `certify-data --compatibility-record` (and `--regional-compatibility-record`) certifies on it with the new basis `compatibility_checked_exact_pair` and stores the record in `src/policyengine/data/compatibility/<country>.json`; a model accepts such a certificate at load only when that file holds a matching record for the running model, wheel and core.
- `python scripts/bundle.py certify-build --country uk|us --national-build <build> (--local-area-build <build> | --keep-regional-release | --drop-regional-release)` certifies a Microcosm build of either country by release and build name. It reads each build's folder at the Hugging Face commit that published it, runs `check-compatibility` on a build made with a model version other than the target and certifies the others on the version they were made with, then runs `certify-data`, regenerates the lock and provenance files, moves the test constants that name the certified build, and runs the strict bundle check (and, for the UK, the Universal Credit floor). It commits the result on `certify/<country>/<national build>/<local-area build>/<model package>-<version>` in a new worktree, with a pull request body listing anything left to a person; `--push` and `--open-pr` publish it, and `--in-place` makes the same changes in the current checkout without committing.

### Changed

- Certify the UK populace data release `uk-frs-calibration-attempt-20261203T195135Z-6608c43f` (microcosm_uk_2024_25, policyengine-uk 2.179.2) into the PolicyEngine bundle manifest.


## [6.21.0] - 2026-12-03

### Added

- Add `native_input_period` for explicit local TIME_PERIOD_ARRAYS files. A four-digit year string sets the input and calculation defaults before the country constructor while preserving each stored period. The option requires a nonempty `.h5` file.
- `pe.uk.calculate_budgetary_impact` and `pe.uk.BudgetaryImpact` give a UK reform's budgetary impact from the government's accounts: the change in `gov_tax`, which counts employer National Insurance, less the change in the government's spending. Spending is `household_benefits` plus the two terms policyengine-uk's `gov_spending` adds to it, because `gov_spending` leaves out what the benefit uprating reforms pay. `pe.uk.configure_budgetary_impact_variables` adds what isn't a default UK output to any number of simulations before they run. The UK `economic_impact_analysis` is unchanged.

### Changed

- Report PR code checks on opened, synchronised, reopened and edited pull requests and on manual dispatch. Skip code jobs when a pull request’s changed paths match the documentation exclusions. Check changelog fragments against the pull request’s target.

  Run UK candidate qualification on manual dispatch only. Install and smoke-test the built wheel before uploading distributions to PyPI.

### Fixed

- Allow explicit local US datasets with `allow_unmanaged=True` to record the local file’s SHA-256 and checked package-version metadata with unverified provenance. Keep the explicit local year-file helpers and standalone long-term loader independent of the unused bundled data.

  Check current US runtime certification for managed materialisation, simulation runs and output reuse, model bundle receipts, model TRACE exports and run records with an attached US model. Validate a supplied bundle TRO against the attached model before writing a run record. Bind year files to their source and runtime. Bind cached US outputs to the calculation inputs, resolved legacy SPM profile, reforms, effective scope, requested columns and runtime. Require self-contained HDF5 for explicit local inputs, including standalone long-term loads, and retain in-file virtual storage. Report a missing absolute US dataset path before checking bundled-data certification.


## [6.20.7] - 2026-12-03

### Fixed

- Correct the survey-weighted Gini coefficient by weighting each income gap by the survey population on either side.


## [6.20.6] - 2026-12-03

### Changed

- Update optional derivation narration to Claude Sonnet 5.5 with low effort, a larger token budget, compatible LiteLLM routing, and no temperature override. Narration rejects incompatible global LiteLLM AnthropicConfig sampling settings and LiteLLM parameter dropping, which can discard the required effort setting.


## [6.20.5] - 2026-12-02

### Fixed

- US simulations built from a dataset (`Simulation(dataset=...)`) list every stored ID and dataset column in the country simulation's `input_variables`, for the reform simulation and its baseline. Since 6.0.0 the US model constructs the country simulation empty and stores the dataset afterwards, and policyengine-core fills the list only at construction, so it held none of the dataset's ordinary columns: only mapped legacy inputs and legacy SPM declarations were listed, plus, in the reform simulation, the five behavioral-response inputs policyengine-us always adds (such as `employment_income_before_lsr`). `marginal_tax_rate` calculates in a copy of the simulation after deleting every value whose variable is not listed, so its copies lost age, location, Social Security and the other dataset inputs. A 67-year-old in Wake County, North Carolina, with $15,000 of earnings and $24,000 of Social Security in 2026 had a `marginal_tax_rate` of 23.64 and a `cliff_gap` of $22,645, against policyengine-us's 0.1174 and $0. A 40-year-old there with $40,000 of earnings, under a reform that raises the 12 % rate to 17 % with a labor-supply substitution elasticity of 0.25, had a labor-supply response of -$591.09, against policyengine-us's -$655.38. Both households now get policyengine-us's values. The federal, state and FICA marginal rates, `marginal_tax_rate_including_health_benefits`, and the variables that attribute income tax revenue to the Social Security and Medicare trust funds (`tob_revenue_total` and the others) delete unlisted values in the same way, so they change too.


## [6.20.4] - 2026-12-01

### Fixed

- `Inequality.run` and its Gini calculation sort incomes with numpy's stable sort, so households with equal incomes are ranked in the order of their rows, and the same rows give the same Gini coefficient and income shares on every CPU. numpy's default sort isn't stable, and on x86-64 it picks its implementation from the CPU, so where tied households with different weights sat at the top 10%, top 1% or bottom 50% cutoff, the reported share could differ between hosts. Where a host's sort had put the tied households in a different order from their rows, the reported value moves. In a check of 20 UK top-share values it moved by up to 9.8e-5 relative, but the possible orders of the tied households at one cutoff gave shares up to 4.3e-4 relative apart, so other runs can move further. The Gini moves in its last bits.


## [6.20.3] - 2026-11-24

### Changed

- Certify the UK populace data release `uk-frs-calibration-attempt-20261122T100732Z-b891aa69` (microcosm_uk_2024_25, policyengine-uk 2.179.2) into the PolicyEngine bundle manifest.


## [6.20.2] - 2026-11-16

### Changed

- Give the Belgian dataset class, the data-producer certification strategy and the certification and legacy-SPM constants Microcosm names, keeping the previous names as aliases.


## [6.20.1] - 2026-11-16

### Changed

- Certify the Microcosm UK pair built on policyengine-uk 2.177.7 and policyengine-core 3.34.10 into the PolicyEngine bundle manifest. The national build is `uk-frs-calibration-attempt-20261115T104657Z-fcfac709` (`microcosm_uk_2024_25`, hub commit `ad84c060`). Constituency and local-authority regions route to the local-area build `uk-local-candidate-f100-s42-20261116T102715Z-e2745e59` (`microcosm_uk_2024_25_dense`, hub commit `4c594d72`). This is the first UK certificate read from Microcosm's build folders: each file is pinned at `releases/<release>/<build>/` and the commit that published it. The UK pin moves from 2.174.1 to 2.177.7, and the shared core pin from 3.33.3 to 3.34.10, which policyengine-uk 2.177.4 and later require.


## [6.20.0] - 2026-11-16

### Added

- `certify-data --accept-regional-model-mismatch` and `scripts/audit_regional_input_surface.py` now cover a US local-area release as well as a UK one. The audit reads the US file's entity tables (or PolicyEngine core's variable/period groups), compares them with the release's build policyengine-us and the installed target, and counts a stored legacy input as supplying its live input where .py renames it. The bundle records the accepted mismatch and its evidence; .py writes no US execution receipts.

### Changed

- Certify the US populace data release `populace-us-2024-spm-20260915` (populace_us_2024) for policyengine-us 2.2.2 with spm-calculator 1.1.0, whose SPM forecast covers 2022–2036 (`335e6755…`), read from its build folder in `policyengine/populace-us`. State and district regions keep the ACS-local release `populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z`, built with 2.2.1, on an audited accepted mismatch: policyengine-us 2.2.1 and 2.2.2 define the same variables and inputs, and no stored column is dropped.
- Document and test the 2022–2036 SPM forecast horizon: 2036 joins the supported household years and 2037 becomes the out-of-horizon example.


## [6.19.0] - 2026-11-13

### Added

- Added ordered UK Scenario plans that preserve modifier order and data-load phases, bind trusted callable sources, and support offline identity verification and worker rebinding.
- Add optional household row filtering to US managed microsimulations while retaining every native projected year and the source dataset provenance.

### Fixed

- Preserve population-mode Medicaid, county and SPM behavior and live identifier inputs when US simulations are built from entity tables, including their baseline arms.


## [6.18.0] - 2026-11-12

### Added

- Bind UK Scenario execution receipts to their actual before- and after-data-load phases, preserving existing single-phase digests and refusing phase flattening through older representations.


## [6.17.2] - 2026-11-11

### Changed

- Test that each UK nation filter keeps exactly the households policyengine-uk's `country` formula assigns to that nation, for every value of its `Region` enum, so the registry's region lists and the model's mapping cannot drift apart unnoticed.


## [6.17.1] - 2026-11-10

### Fixed

- `Simulation.ensure()` now runs and saves the simulation after leaving the handler for its saved-output lookup, so an exception raised by `run()` or `save()` no longer carries the handled `FileNotFoundError`, `StaleOutputError` or unexpected load error as its implicit context, and its traceback no longer begins with the lookup's. What `ensure()` loads, runs, saves, caches and logs is unchanged.


## [6.17.0] - 2026-11-09

### Added

- `pe.us.calculate_household` accepts a list of groups for `marital_unit`, `family`, `spm_unit` and `tax_unit`. Each group is a mapping with `members`, a list of indexes into `people`, plus its own inputs, and each person belongs to exactly one group of the entity. An entity passed as a list comes back as a list of results in the same order, with one axis series per group under axes. A mapping still puts every person in one group, so existing calls return the same results. Callers can now give children and other adults their own marital units. With one marital unit for everyone, Medicaid's optional pathway for seniors and people with disabilities gave a single parent with one child the couple's income limit, and SSI added a child's earnings to the income of aged parents.

### Changed

- `calculate_household` now reads a list passed as `marital_unit`, `family`, `spm_unit` or `tax_unit` as a list of groups, so an empty list or a list of key-value pairs, which it used to turn into a mapping of inputs, now raises.


## [6.16.1] - 2026-11-09

### Changed

- Certify Microcosm UK for policyengine-uk 2.174.1: the national `microcosm-uk-2024-25-national-20261107T020434Z-eeb6093e` (`microcosm_uk_2024_25`), built with 2.174.1 from PolicyEngine/microcosm#1535 at `dc00d158f`, and the local-area cut `microcosm-uk-2024-25-dense-20261107T173210Z-38605444` (`microcosm_uk_2024_25_dense`), which constituency and local-authority regions route to. The national adds the FRS full-time education flag, which Universal Credit's education condition reads, and binds ONS's single years of age 16 to 24 by sex. The local-area cut is built from the same spine at `03c31df56`, which adds two commits to `dc00d158f`: one local council tax cell deferred (`edd051ecc`) and its gate-only sign-off (`03c31df56`). It is also on 2.174.1, so both certify on their own build. The UK model pin moves from policyengine-uk 2.151.0 to 2.174.1 (policyengine-core stays 3.33.3), so UK results change with both the model and the data. From policyengine-uk 2.170.0 (PolicyEngine/policyengine-uk#2719), UK current law includes the Autumn Budget 2026 measures: the Household Energy Payment, the Pension Tax Allowance, the Carer's Allowance taper, the higher savings and property income rates, the £3,000 trading allowance, and the fuel duty and domestic electricity VAT extensions.


## [6.16.0] - 2026-11-06

### Removed

- Removed `policyengine.provenance.supported_years`, `UnsupportedDatasetYearError` and the `allow_unsupported_years` argument of the UK and US `create_datasets` and `ensure_datasets`, which no longer check requested years; the Public API defines the supported years instead. The US functions again create year files for any requested year, including years before the dataset's data year such as 2022 and 2023 for `populace_us_2024`, which holds almost no data for them, and a UK year outside policyengine-uk's projection again fails with `No dataset found for year ...`.


## [6.15.0] - 2026-11-05

### Added

- Certify Microcosm builds published side by side in their own release folders (`releases/<release>/<build>/`, with no Hugging Face tag): a release manifest that names its `release` and `build` as strings is certified from that folder, its own files are pinned inside it at the certified revision, and its `build` names the certificate, so two builds of one release never match. Certification refuses such a build unless the repository's `releases.json` at `main` lists it, has not withdrawn it, and is a record the release writer's parser accepts, and refuses any of its own files that is not a bare file name directly inside its folder. Such a manifest's build details (`built_at`, `built_with_model_package`, `built_with_core_package`) are read from its top level. At import, a remote or local manifest that names another release or build than the bundle's pinned folder is refused. Manifests published before this layout are read as before, and certified only from a repository with no `releases.json` at `main`.


## [6.14.0] - 2026-11-05

### Added

- CI now fails a pull request whose head commit holds agent or job notes: a `.job/`, `.job-git/` or `.diag/` folder at any depth, or `HANDOFF.md`, `handoffs.jsonl`, `PR_BODY.md`, `PR-BODY.md`, `REPORT.md` or `PROGRESS.md` at the repository root. The new Agent notes workflow runs the default branch's `.github/check-agent-notes.sh` on every pull request, which the code workflow's path filter would skip, including when one is retargeted. It also checks main on every push and once a day, since a skip instruction in a commit message can skip the pull request and push runs but not the daily one. `.gitignore` now ignores the three folders.


## [6.13.0] - 2026-11-03

### Added

- Added `policyengine.provenance.supported_years(country_id, dataset_path)`, which returns the years the installed country model supports a single-year dataset for: the years its `extend_single_year_dataset` projects the file to, built as the model's own `Simulation` builds them and without running any formula, from the data year onwards. The UK runs to policyengine-uk's default projection end (2024–2032 for a 2024–25 dataset on policyengine-uk 2.151.0). The US runs from the data year to the earlier of policyengine-us's default projection end and the last year of spm-calculator's SPM forecast (2024–2035 for `populace_us_2024` on policyengine-us 2.2.1 and spm-calculator 1.0.0), so society-wide runs no longer accept US years before the data year, such as 2022 and 2023. The UK qualification check and execution receipts now use this function rather than their own copies of the rule. Added `UnsupportedDatasetYearError`, a `ValueError` whose message and `country_id`, `dataset`, `years` and `supported_years` attributes name the refused years, the country and the supported years.

### Changed

- `create_datasets` and `ensure_datasets` (UK and US) now raise `UnsupportedDatasetYearError` for a requested year the source dataset is not supported for, after making the source available and before creating any year file; `allow_unsupported_years=True` turns the check off. The US used to create year files for any year, from inputs policyengine-core carried forward or uprated, and the UK failed with `No dataset found for year ...`. Year files that already exist are loaded without the check, so a US year file that an earlier release created for an unsupported year is still reused until it is deleted.

### Removed

- Constituency and local-authority result rows (`compute_uk_constituency_impacts`, `compute_uk_local_authority_impacts`, `ConstituencyImpact` and `LocalAuthorityImpact`) no longer have `x` and `y` keys, the hex-map positions copied from the area lists. A lookup CSV passed as `constituency_csv_path` or `local_authority_csv_path` may still have `x` and `y` columns; they are ignored.

  The packaged UK area lists no longer have `x` and `y` columns: `data/uk_geography/constituencies_2024.csv` now has `code,name,region,country` and `local_authorities_2023.csv` has `code,name`, with every row, code, name and the row order unchanged.


## [6.12.1] - 2026-11-03

### Changed

- The pull-request and push-to-main Test jobs may run for 105 minutes instead of 90. On Python 3.11 to 3.13 they now take 65 to 90 minutes, and one of them was often cancelled at the 90-minute limit with no failing test.


## [6.12.0] - 2026-11-02

### Added

- `certify-data --accept-regional-model-mismatch REASON --regional-input-surface-evidence AUDIT.json` (UK only) keeps a local-area release routed when it was built on another policyengine-uk version, and records the reviewed mismatch as `regional_certification` in the bundle instead of refusing; area receipts are uncertified. `scripts/audit_regional_input_surface.py` writes the audit, reading the release's build model in a throwaway `uv run` environment, and `verify_regional_certification` checks an area receipt's record of the exception.
- Model versions publish the metadata the Public API could only read through the private `_load_system()` method: each model version's `entities` (key, plural and person flag) and `basic_inputs`; each variable's `is_input_variable`, `hidden_input`, `module_name`, `enum_values` (each value with its label, as declared) and, where its `adds` or `subtracts` names a parameter, `adds_parameter_path` or `subtracts_parameter_path`; each parameter's `economy` and `household` flags; and each bracket schedule as a parameter node with its stored label. Existing fields are unchanged: `adds` and `subtracts` still hold the list as of 2025-01-01.

### Fixed

- Require a byte-bound input-surface audit when accepting a UK regional model mismatch. The audit compares the regional H5's stored columns with the regional release's build model as well as the target model: it refuses columns the build model defines and the target does not, records columns neither model defines as never modelled, and reports as defaulted only target inputs the file does not store that were not build-model inputs. Certification reads both models again rather than trusting the evidence's lists, records that the stored columns are the auditor's (`stored_columns: auditor_attested`), and adds a limitation naming the defaulted inputs. The bundle and TRACE record the result and limitations and preserve the regional manifest digest and area build model; an area run's execution receipt carries a summary bound to the record's digest and stays uncertified. Dropping the regional release removes its exception record.

  Refuse regional releases that explicitly name a different model package, and forward empty CLI reasons so certification rejects them, as it rejects reasons with no visible character. Document that the UK loader silently skips unknown columns.


## [6.11.1] - 2026-10-27

### Changed

- Certify the Microcosm UK pair built on policyengine-uk 2.151.0 (microcosm `67ee2ddf3`): the national cut `microcosm-uk-2024-25-national-20261025T091414Z-a6299504` (`microcosm_uk_2024_25`) and, for constituency and local-authority regions, the local-area cut `microcosm-uk-2024-25-dense-20261026T105309Z-c9df4b86` (`microcosm_uk_2024_25_dense`), both built from one spine. The UK model pin moves from policyengine-uk 2.132.6 to 2.151.0 (policyengine-core stays 3.33.3), so UK results change with both the model and the data. From policyengine-uk 2.134.0 a capital gains tax reform scales realised gains by a retention-rate elasticity of 1 by default (`gov.simulation.capital_gains_responses.elasticity`); set it to 0 for a static costing. With a Hugging Face token set, importing policyengine with any policyengine-uk other than 2.151.0 raises.


## [6.11.0] - 2026-10-25

### Added

- Support opt-in local data release manifests pinned by the installed bundle TRO, with fail-closed verification and a distinct runtime certification basis for offline Budget-day runners. Reject conflicting TRO hash assertions and require local and fetched manifest artifacts to agree with the installed bundle.

### Fixed

- UK runs now recalculate after each step that changes the built simulation: the policy's simulation modifier, the dynamic's parameter values written after it, and the dynamic's simulation modifier. Each step ends by dropping every value the simulation has calculated, keeping its inputs, including values a modifier stores with `set_input`, so the next step and the output read values calculated from the simulation as that step left it. Before, a value calculated before one of these steps kept its old value. A dynamic's parameter values written after a policy modifier missed every value the modifier had calculated, so a dynamic adding £1,000 a year to Child Benefit left a policy-warmed Child Benefit unchanged. Values a policy modifier calculated before storing an input with `set_input` did not include that input. A failed step still drops what it calculated, then ends the run. Runs without a simulation modifier are unchanged; with one, values the modifier calculated are calculated again afterwards. Labour supply responses to dynamic elasticities written after a policy modifier also need a policyengine-uk release with PolicyEngine/policyengine-uk#2673; on policyengine-uk 2.132.6 the response stays zero even without a modifier.


## [6.10.2] - 2026-10-24

### Changed

- - CI test and check jobs can run on another runner pool named by the repository variables `CI_RUNNER_X64`, `CERTIFY_RUNNER_X64` and `CI_RUNNER_EVENTS`, and the jobs `CI_RUNNER_X64` can move now hold a read-only token. With no variable set, every job runs where it does today.


## [6.10.1] - 2026-10-22

### Fixed

- Stop trusting the compromised eMudhra (emSign) intermediate CA certificates in CI and in environments installed from `uv.lock`. The lock now pins certifi 2026.10.19 (was 2025.8.3), which removes the root "emSign ECC Root CA - G3", and hf-xet 1.7.0 (was 1.1.9), which checks certificates against the operating-system CA store instead of a compiled-in CA list that included that root. Every workflow now pins uv 0.13.4 (was 0.12.14), whose compiled-in CA list also removes it, and `uv.lock` is regenerated with that uv. The package's dependency ranges are unchanged.


## [6.10.0] - 2026-10-21

### Changed

- Switch the UK default dataset from the Enhanced FRS 2024-25 (policyengine-uk-data 1.58.1) to Microcosm UK 2024-25 (`microcosm_uk_2024_25`, cut `microcosm-uk-2024-25-national-20261019T083323Z-6cba5d71`), certified with policyengine-uk 2.132.6 and policyengine-core 3.33.3, the versions it was built with. Constituency and local-authority regions now load the Microcosm local-area release (`microcosm_uk_2024_25_dense`, cut `microcosm-uk-2024-25-dense-20261019T000432Z-ee5c2dbe`) and are in the default UK region registry. UK results change with the data. The national file has no constituency or local-authority codes, so constituency and local-authority outputs (`compute_uk_geography_disclosure` at those levels, `compute_uk_constituency_impacts`, `compute_uk_local_authority_impacts`) need simulations on `microcosm_uk_2024_25_dense`, and receipts for those runs are uncertified: the certificate covers the national dataset only. The Enhanced FRS 2024-25 datasets stay loadable by name. Data certificates now say how they cover policyengine-core: by default one follows the bundle's core pin (`core_binding: bundle_pin`, as the UK certificate does; the Microcosm releases claim core 3.33.3), and certification and `bundle.py check --include-tros --strict-tros` warn when the pin is outside a release's core claims, as it is for the US release today; `--core-version` binds the core instead (`core_binding: certified`). With a Hugging Face token set, importing policyengine with any policyengine-uk other than 2.132.6 raises, as it did before for versions the Enhanced FRS release did not claim. The certified default is below the Universal Credit caseload floor (0.897 of the floor's 6.7m benchmark, policyengine-uk-data's derivation; Microcosm calibrates to DWP Stat-Xplore's 6.2m), an exception accepted and recorded in the data certification skill. UK candidate promotion now closes the pull requests of pairs from another data line than main's certificate, at the commit their receipt qualified, and recovery no longer re-dispatches attempts for such pairs.

### Removed

- The Enhanced FRS weight matrices (`parliamentary_constituency_weights`, `local_authority_weights`, `local_geography_weights`) no longer resolve by name, now that the UK default is Microcosm UK and its area regions use the Microcosm local-area release.


## [6.9.0] - 2026-10-20

### Added

- Ship the UK constituency (2024, 650 including Northern Ireland) and local-authority (April 2023, 361 including Ards and North Down) lists with the package, so area regions and geography output labels no longer depend on GCS. Certify a UK regional release with `certify-data --regional-manifest-uri`: a Microcosm local-area release, or, for a national-first switch, the enhanced FRS with its area weight matrices (`--regional-release-kind area_coded_national`). Constituency and local-authority regions load the routed dataset and join the default registry when it is a local-area release. Add the Universal Credit coverage floor check (`scripts/check_uk_uc_floor.py`) for UK default switches.

### Fixed

- Constituency and local-authority regions were empty when requested, because their GCS download helper no longer exists in policyengine-core. Certification now names a build by its cut tag when the release has one, refuses a regional release that does not serve the pinned model version (and core, with `--core-version`) by its own claims, and refuses a re-certification that would silently drop a bundle's regional routing (`--drop-regional-release` removes it on purpose, and cannot be combined with `--regional-manifest-uri`). Automated UK qualification no longer orders a candidate from another data line against main's certificate: with a Microcosm certificate on main, every uk-data pair compared as newer and would have been promoted back. Such a pair is now skipped (`other_line`) unless forced, and promotion never readies or closes it.


## [6.8.0] - 2026-10-19

### Added

- Documented and tested policyengine-uk's capital gains realisation response, whose default from policyengine-uk 2.134.0 is a retention-rate elasticity of 1.0 (policyengine-uk#2396). Results don't change until policyengine.py pins 2.134.0 or later. From then on, a UK CGT reform with no elasticity set realises gains at that elasticity on every entry point, where it was costed statically, and gains qualifying for Business Asset Disposal Relief take the same 1.0. The default leaves results without a reform unchanged. Reforms that move marginal rates on gains, including some income tax reforms, include the response. The Budget reform contract (2.1.0) adds a case for gains partly qualifying for the relief, which waits on that pin like `cgt_default_response`. See the Reforms guide for the static settings, the sensitivities and the marginal tax rate convention.


## [6.7.6] - 2026-10-19

### Fixed

- The UK qualification job may now run for up to 330 minutes, so candidates whose gates take over two hours, now that the household contract route runs, finish instead of being cancelled and re-staged.


## [6.7.5] - 2026-10-18

### Changed

- US state and congressional-district regions use the ACS-local Populace dataset again: the rebuilt release `populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z` (PolicyEngine/microcosm#1263), in which every SPM unit has a classified adult. This ends the temporary national-file filter of #604. The rebuild is registered as a legacy SPM source with the ACS household-population scope rule, so its group-quarters units stay outside SPM measurement, as for the previous release.


## [6.7.4] - 2026-10-18

### Changed

- The UK replay qualification gate records narrowly scoped data-limited exceptions under policy d1344-replay-regressions-v2. A matching regression requires coherent zero candidate effects, approved input lineage, and digest-bound Budget-input and positive-input probe evidence from the same candidate-pair attempt. Named acceptance must restate the publication designation; unmatched failures still fail.

### Fixed

- Replay exceptions reject nonzero candidate effects at every reported fiscal level and retain cumulative usable-input history across certified pairs. Budget-input evidence is bound to the exact pair and attempt, status maps must agree with missing-input claims, and probe evidence must match the installed model and recorded baseline/reform arithmetic.


## [6.7.3] - 2026-10-17

### Changed

- Contract 2.0.0 of the UK Budget reform contract resolves cos d1344: after a freeze ends, the personal allowance, basic rate limit and aligned NICs thresholds are checked against indexation from the frozen amount (ITA 2007 ss21 and 57), and the six pending checks become gating ones; the sampled property uses the same statutory oracle for the allowance.


## [6.7.2] - 2026-10-17

### Fixed

- The UK Budget reform contract's household route imports the UK model module directly, so it runs in the qualification gate, whose scripts skip the country imports that set `policyengine.uk`; every household-route row there had errored.


## [6.7.1] - 2026-10-17

### Fixed

- The UK Budget reform contract's population rows no longer report a count of survey records from 1 to 9 (it reads "fewer than 10"), or a total over fewer than 10 changed records, and they state each condition they test as a flat true/false finding in `detail`.


## [6.7.0] - 2026-10-16

### Added

- Qualification reads policyengine-scorecard#183's receipts. The vendored replay receipt schema and its mirrors now carry the base's own grid record (`diff.base_events`) and the candidate's missing and unsupported measure-years. A gap counts as known only when the base's record lists the same measure-year as inert, or missing and supported.


## [6.6.0] - 2026-10-16

### Added

- Qualify each new policyengine-uk wheel or uk-data release automatically before promotion. The new `certify-uk-release` workflow and `scripts/check_uk_candidate.py` resolve and deduplicate the candidate pair. They build a candidate commit with the manifest, pins, lock, TRO and test constants regenerated together, and run mandatory gates on it, none of which can be skipped: installed versions, wheel hashes, core compatibility, data access, dataset bytes, supported years, Budget inputs, the reform contract and metric review bounds. The metric review reads the aggregate-impact tool's small-cell format: a figure from fewer than 10 records is never compared, a change that would come from one goes to review, totals rebuilt without different suppressed figures are lined up from published figures where they are sums, a skipped check counts as not run, and only reports in that format are written to the ledger. From the reform contract's population checks, which run on the survey data, the ledger publishes each row's fixed fields (check, route, status and the like) and only the top-level true/false findings of its detail; `docs/engineering/runbooks/uk-qualification.md` explains how to see a failed check's figures locally. They also send policyengine-scorecard an immutable replay request, record a qualification receipt in the `uk-qualification-ledger` branch, and promote in order. Certification gains an exact `qualified_exact_pair` basis backed by the ledger receipt, together with a core compatibility check. The release dispatch now carries the certified UK bundle identity and goes to the Budget dashboard and the scorecard as well.
- Added `UK_REGION_GSS_CODES` in `policyengine.outputs.uk_geography_disclosure`: the ONS GSS code of each UK region, under every spelling a household output may carry (GSS codes, the engine's region enum names and Microcosm's pseudo codes for the nations).

### Changed

- `compute_uk_geography_disclosure` now keys regions on ONS GSS codes (`E12000001` to `E12000009` for England's regions, `W92000004`, `S92000003` and `N92000002` for Wales, Scotland and Northern Ireland), whether the household output carries `region_code_oa` or only the stored `region`, so releases from national and local datasets publish the same codes. Microcosm's pseudo codes for the nations map to the country codes, `UNKNOWN` is unassigned, and any other region value raises. Region codes in `parent_of`, in `prior_public` and in region weights passed with `area_weights=` must be GSS codes. Region rows from national datasets used to carry the engine's enum names, and enum names in `parent_of` or `prior_public` were accepted; they now raise.
- The UK qualification replay gate applies policy d1344-replay-regressions-v1. It fails lost results, lost responses (a measure-year the candidate lists as inert, or a measure-year total of £0 against a base at least the diff's bound away), mapping flags and incomplete grids. It sends every other flagged move to a named reviewer. Each receipt records the policy id and its text's SHA-256. Automatic UK promotion is on (d1344): a qualified candidate still built on current main is moved onto main, by a push leased on its parent, once every check of its own runs on its own tree has passed. Runs of pull requests from other branches or forks at the same commit are not counted; a candidate whose runs may not all be its own pull request's against main (its branch has another pull request that is open or ran at its commit, whatever that one's base, or its own pull request's base was ever changed) is refused with an error, since GitHub does not record which pull request or base a run is for, and a base renamed into main records no event. Candidate pull requests are found through GitHub's listing of this repository's own branches, which forks' pull requests cannot crowd out, and every write to one goes by its number. Refresh re-runs a candidate's failed, timed-out or cancelled runs up to four attempts within GitHub's 30-day window, and a candidate left waiting on a run it will not re-run fails the promote run with an error naming it.

### Fixed

- Receipts no longer refuse a measure helper whose quoted `Annotated` metadata contains `|` (for example `List['Annotated[float, "weekly | monthly"]']`), still refuse a union hidden under a name a helper rebinds (`from typing import Tuple as Annotated`), and inspect deeply quoted annotations without a recursion error. A parameter path such as `'gov.hmrc.income_tax.rates.uk[0].threshold'` no longer counts toward the inspection limit, and a lazy loader whose module `__getattr__` raises no longer crashes the receipt. Receipts now refuse a typing generic over a local import of a module not yet loaded (for example `Optional[statistics.NormalDist]`), an attribute of something other than a module inside a typing generic or subscripted with a union (`List[pd.DataFrame.dtypes]`, `HTTPStatus.OK.phrase[0 | 0]`), a function holding a string too deeply nested to parse, and a function whose forward references exceed 100,000 inspected nodes. The `Literal` and `Annotated` exemption is withheld from a function when code anywhere in the module could rebind typing names by a route the receipt can see (`sys.modules`, `setattr` through an alias, a forward reference that calls code or stores to an attribute or subscript). The docs now say which uses of `id` and the other refused names are refused, and which routes the exemption does not follow.
- The disclosure release check no longer passes in silence when area codes do not match. `Release.check()` now raises `DisclosureError` for a `parent_of` value that is not an area of the parent level, and for a `prior_public` cell at a level the release holds whose area code is not an area of that level: of the estimates for the cell's reform and year when the release holds them, and of any of the level's estimates otherwise. A prior table on older boundaries therefore raises even for a year the release does not hold, so filter those cells out first. `Release()` refuses a prior cell with an unknown outcome. Such codes used to leave the nesting and earlier-publication checks with nothing to check, so they returned no finding. Prior cells at levels the release does not hold are still accepted, but `compute_uk_geography_disclosure` raises for one at a level that is not a UK level, since that is a misspelling. The adapter also reads the stored `region` when `region_code_oa` gives no household a region, and raises a clear error when a requested level's column gives no household an area, instead of a `KeyError` from the check. The messages give counts, never codes or values.
- The push-to-main Test job now times out at 90 minutes, as the pull-request one does, so a slow but passing suite no longer cancels the run before versioning and leaves the release unpublished.


## [6.5.0] - 2026-10-15

### Added

- Updated the UK Budget reform contract to version 1.1.0. Its rate-blending case, `mid_year_blended_rate`, now holds capital gains realisations fixed (both elasticity conventions zero and no separate Business Asset Disposal Relief elasticity), so its static expected values hold whatever realisation response policyengine-uk applies by default. Added `cgt_retention_response`, which checks the response itself: with a retention-rate elasticity of 1, a 20% basic rate from 6 April 2027 scales realised gains by (1 - 20%) / (1 - 18%) on every route. Added `cgt_default_response`, the same reform with no response settings, so the report shows the default response policyengine-uk applies; its checks expect the retention-rate elasticity of 1 that policyengine-uk#2396 makes the default, and report as pending (without gating) until policyengine.py pins that release. Each case also checks that all three response settings reached the model. `capital_gains_response()` builds a case's elasticity changes.
- Added a record of the capital gains realisation response to UK runs (`policyengine.tax_benefit_models.uk.capital_gains_responses`). Each population run records the policyengine-uk release and where it was installed from when that is not a package index, the caller's explicit `gov.simulation.capital_gains_responses` settings in the order they apply and, where the installed policyengine-uk reports it, the response it resolved after every reform and modifier. The record is kept with the output dataset (`metadata`), in the release bundle, the run record and the saved output file; household results carry it under `provenance`, and managed microsimulations under `policyengine_bundle["capital_gains_responses"]` for each year. UK cache and saved-output identity now includes a digest of the explicit settings, and a saved UK output is reused only under the same settings and the same policyengine-uk release from the same source (never from a local directory install). Each saved UK output is therefore calculated once more after upgrading, so a job that relies on a warm UK cache takes as long as a cold run the first time. Added `StaleOutputError`, a `ValueError` that `load()` raises for a saved output it refuses (UK and US alike); `Simulation.ensure()` logs the reason at INFO and runs the simulation again, instead of logging a warning with a traceback.
- Add execution receipt schema v1 (`policyengine.provenance.receipt`), which records exactly what produced a UK result. It records the installed wrapper, model and core versions, with wheel hashes only when the builder verified them against the wheel RECORD, plus the data release and the SHA-256 of the simulated dataset bytes. The certificate digest is attached only when the certificate covers that model, core, dataset and wrapper. The receipt also carries reform and baseline digests, which refuse modifiers they cannot bind, and the fiscal-year convention. Digests use RFC 8785 canonical JSON over strict JSON values (`policyengine.provenance.canonical`), and the JSON Schema ships at `policyengine/data/schemas/execution_receipt.v1.schema.json`.
- Added `composed_reform_identity` and the `policyengine-uk.scenario_composition/v1` representation, so an execution receipt can bind several reforms applied in one run, in order.
- Execution receipt reform digests accept infinite parameter values (an uncapped threshold is `.inf`), encoding `inf` and `-inf` as `{"$nonfinite": "Infinity"}` and `{"$nonfinite": "-Infinity"}`. A payload that uses the key `$nonfinite` itself is refused, and finite payloads digest as before.
- Budget reform contract case rows now carry `reform_identity`, the reform as a receipt binds it (`ReformIdentity`, named by the case id), for the representation each route consumes, or `null` with `reform_identity_unavailable` where receipt schema v1 cannot bind it; property, population and run-level rows carry `null` with the reason.

### Changed

- The pull-request Test job may run for 90 minutes instead of 60. It now takes 30 to 54 minutes per Python version, and runs on 3.12 and 3.13 were cancelled at the 60-minute limit.

### Fixed

- Receipts no longer refuse a process started within a second of an install: on Linux, psutil's process start time can read about a second early, so install metadata written just before the start looked newer than the process. Metadata written more than two seconds after the reported start is still refused. An install within two seconds after the reported start is therefore not detected.
- Re-locked `uv.lock` with the pinned uv 0.12.14. Two dependency markers written by another uv version made the release's version bump rewrite the lock, which the reviewed-lock check rejects, so no release has published since #571.
- The UK Budget reform contract's shared-parameter check now catches list-valued parameters changed in place and changes to node or scale metadata or a scale's band count.


## [6.4.3] - 2026-10-15

### Changed

- The UK Budget reform contract's Universal Credit allowance check is tested on both runs: each must hold finite values and keep every payment at or above the payable floor, to within a penny. Beyond the payable floor, the check does not bound how far deductions rise: policyengine-uk scales every deduction type with the standard allowance, while the law holds some, such as advance recovery, fixed (policyengine-uk#2410).


## [6.4.2] - 2026-10-15

### Fixed

- The UK Budget reform contract's Universal Credit allowance check now asserts on the award before deductions, and bounds how far deductions can lower the amount paid.


## [6.4.1] - 2026-10-15

### Changed

- The UK Budget reform contract report gives each assertion a unique id, and the population checks declare the rows a full run emits.
- Certify policyengine-uk 2.130.1 with policyengine-uk-data 1.58.1 (enhanced_frs_2024_25) as the UK default pair, on the publisher's compatibility claim.


## [6.4.0] - 2026-10-14

### Added

- Added `policyengine.disclosure`, a self-contained layer for statistical disclosure control and uncertainty on area-level outputs, and `compute_uk_geography_disclosure` for UK regions, constituencies and local authorities. Each published number rests on at least 10 distinct survey households (clones counted once through `source_household_id`), carries a 90% bootstrap interval and is rounded to the order of its standard error. Rows are `reported`, `approximate` or `withheld`. A release check reports numbers a reader could recover by subtraction across geography levels, a package and its components, and earlier publications. Keyed noise per survey household is available behind `DisclosureSettings(noise=True)`. `validate_public` and `python -m policyengine.disclosure validate` check the format of published files. UK runs now keep `source_household_id` and `region` on the household output when the dataset provides them.

### Changed

- Deprecated `compute_uk_constituency_impacts`, `compute_uk_local_authority_impacts` and their `ConstituencyImpact` and `LocalAuthorityImpact` classes. Their output is not disclosure-controlled; use `compute_uk_geography_disclosure` instead. They now log a warning through the `policyengine` logger and emit a `DeprecationWarning`, and otherwise behave as before.


## [6.3.4] - 2026-10-13

### Changed

- `Poverty.rate` is now `None`, not `0.0`, when nobody in the group is measured (its weighted population with a poverty status is zero), for every source. `headcount` and `total_population` are unchanged, and the poverty DataFrame helpers report the rate as missing. Callers that format or subtract rates must handle `None`.
- US state and congressional-district regions temporarily filter the certified national dataset again, as in 6.2.1, because the ACS-local release lacks source-backed SPM independence and canonical SPM refused every state-region run (PolicyEngine/microcosm#1263).

### Fixed

- Measure SPM poverty on legacy certified US sources that predate SPM measurement-scope declarations, such as the ACS-local Build O release. Following Census's ACS household-population method, ACS group-quarters units are outside the SPM measurement: their SPM results are missing instead of stopping the run with `SPM_COMPOSITION_REQUIRED`, and poverty rates count measured people only. Ordinary tax and benefit results are unchanged.
- Supply the certified SPM independence role from the national release for the ASEC and PUF records of legacy certified US sources, so independent-teen SPM units are measured instead of stopping SPM calculations.


## [6.3.3] - 2026-10-13

### Changed

- `create_datasets` stamps each US year file with the register of renamed stored inputs it was cut under and a year-file format revision. `ensure_datasets` creates a year file again, and `load_datasets` refuses it, unless its stamp matches this release exactly. A year file cut before a rename was registered, which may have lost that input, is therefore not reused. `load_datasets` says why it refuses a file, naming the renames the file may lack when its register is the reason. Year files written before the stamp existed are created again once.


## [6.3.2] - 2026-10-12

### Changed

- - Publish to PyPI with trusted publishing instead of the organisation-wide PyPI token.


## [6.3.1] - 2026-10-12

### Changed

- Certify policyengine-uk 2.126.12 with policyengine-uk-data 1.58.0 (`enhanced_frs_2024_25`), on the publisher's compatibility claim in the 1.58.0 release manifest; policyengine-core stays at 3.33.0. Reforms keyed from 6 April, such as `2026-04-06.2100-12-31`, now apply in that fiscal year. Baseline UK results change with policyengine-uk 2.125.2 to 2.126.12, chiefly fuel duty (+2.04%, from litre divisors on DESNZ pump prices), income tax (+0.29% to +0.45%, from banding savings and dividend income above property income), Carer's Allowance (-2.2% to -3.5%, from applying the earnings limit) and Pension Credit in 2025.


## [6.3.0] - 2026-10-12

### Added

- Added the UK Budget reform contract (`policyengine.tax_benefit_models.uk.budget_reform_contract`), version 1.0.0. `run_budget_reform_contract()` checks that dated reforms (an April rate change, a finite change, an extended freeze, an April uprating schedule, a mid-year blended rate, a CPI-driven indexation change, a scenario or policy combining a parameter-setting modifier with dated changes, an unknown path, and each route's documented key readings) give independently derived results through the policyengine-uk and policyengine.py routes, leave the baseline and later unreformed runs unchanged, and survive bounded property sampling. It returns a JSON report for release qualification.


## [6.2.7] - 2026-10-12

### Fixed

- Align UK household and population reform routes with policy effective dates and inclusive date intervals, reject ambiguous bare-year keys, and pass parameter reforms at country-model construction so dated changes are reprocessed when supported by policyengine-uk. A UK policy or dynamic carrying both parameter values and a simulation modifier (as a `Policy` or `Dynamic` sum does) now applies its values and then its modifier, where the modifier used to replace the values.


## [6.2.6] - 2026-10-10

### Changed

- Certify policyengine-uk-data 1.58.0 (`enhanced_frs_2024_25`) as the UK default, and pin policyengine-uk 2.125.1 and policyengine-core 3.33.0. The data was built with policyengine-uk 2.122.2 and core 3.32.13; the publisher's compatibility claim in the 1.58.0 release manifest covers the newer versions. UK results change with the new data release and with the policyengine-uk updates since 2.102.3, including Housing Benefit's Guarantee Credit passport now keyed on receipt.


## [6.2.5] - 2026-10-09

### Fixed

- Add opt-in verified US state/year preparation and temporarily assume WIC claiming only for missing participation decisions on identified ACS people, preserving donor decisions and country-model eligibility.


## [6.2.4] - 2026-10-09

### Fixed

- UK population runs now anchor the State Pension on the survey year their data was projected from, as policyengine-uk does, so a run of a UK year file matches policyengine-uk on the certified dataset, with or without a reform. Before, it took the projected year as the survey year: the State Pension was uprated by CPI rather than the triple lock, and State Pension rate reforms had no effect on it under policyengine-uk 2.102.3 and were understated under 2.123. Projected year files now also store the survey year's tables, which doubles their size. `ensure_datasets` regenerates year files from earlier releases and `load_datasets` refuses them; `Simulation.load()` refuses UK outputs saved by earlier releases, and `Simulation.ensure()` runs them again.


## [6.2.3] - 2026-10-09

### Changed

- Give every lint, test, docs and paper CI job a timeout, so a hung job frees its shared GitHub Actions runner instead of holding it for six hours.

### Fixed

- Filter UK country simulations using stored household regions, selecting all nine English regions for England and preserving entity relationships and weights without requiring a derived country column.


## [6.2.2] - 2026-10-07

### Changed

- Use the ACS-local Populace dataset by default for US state and congressional-district simulations while retaining the sparse Populace dataset as the national default.


## [6.2.1] - 2026-09-30

### Changed

- Update the certified PolicyEngine bundle to PolicyEngine Core 3.32.10.
- Run the full Python test matrices on GitHub-hosted Ubuntu machines and cancel earlier workflow runs when a pull request receives a new commit.

### Fixed

- Correct the US and UK TRACE composition fingerprints after the PolicyEngine Core 3.32.10 bundle update, and run the authenticated TRACE comparison on same-repository pull requests.


## [6.2.0] - 2026-09-29

### Added

- Documented the default headline poverty measure (UK: absolute poverty before housing costs) and the reasons for it.

### Changed

- Bump policyengine-uk to 2.102.3, which rebases the absolute poverty line to HBAI's FYE 2025 reference year (431.69 BHC / 373.89 AHC a week at FYE 2025, as DWP has reported it since March 2026), and certify the UK data release `policyengine-uk-data-1.56.16` (enhanced_frs_2024_25) for it on the publisher's compatibility claim. UK absolute poverty rates rise: in 2026-27 on the certified enhanced FRS, by about 4 points overall and about 7 points for children after housing costs. The bump also brings every policyengine-uk change since 2.90.2, including relative poverty measured on the median over individuals (policyengine-uk#1865).


## [6.1.2] - 2026-09-27

### Changed

- US files written before the WIC take-up mapping are no longer reused, because they may have lost the draw or were calculated without it. `Simulation.load()` raises for a saved US output that has no record of renamed stored inputs (`Simulation.ensure()` calculates it again), `load_datasets` raises for such a year file, and `ensure_datasets` creates such year files again.

### Fixed

- Map the stored US WIC take-up draw `would_claim_wic` onto `takes_up_wic_if_eligible` when loading US data, so policyengine-us 2.x no longer gives WIC to every WIC-eligible person in data that stores the draw under its old name, such as the certified default. `Simulation.run()`, `managed_microsimulation` and `create_datasets` apply the mapping and record the renames applied (output dataset metadata, `release_bundle`, saved output and year files, run records and `policyengine_bundle`). A stored table that is not in the simulation's person order, or that stores the draw for only part of a year, is refused. The mapping turns itself off once the data stores `takes_up_wic_if_eligible` or the engine defines `would_claim_wic` again.


## [6.1.1] - 2026-09-22

### Fixed

- Decode enum values to their names in US household calculation results.


## [6.1.0] - 2026-09-21

### Added

- Allow bundle consumers to download and verify certified datasets and write a receipt without installing Python packages.


## [6.0.0] - 2026-09-15

### Breaking changes

- Require Python 3.11–3.14, matching the supported runtime range of the canonical US model bundle. Install checks now cover that complete range.
- Use the bundle-pinned canonical SPM configuration across US household and population simulations, require explicit geography for SPM-dependent outputs, reject formula-owned SPM inputs, and retain serialisable selection and calculation provenance across results and replay.

### Changed

- Validate independently pinned SPM bundle settings, verify published calculator wheel identities, and support explicitly uncertified local-wheel development fixtures ahead of the production promotion that follows this release.
- Pin the canonical PolicyEngine tuple: policyengine-us 2.2.1, policyengine-core 3.32.5 and spm-calculator 1.0.0.
- Documented that SPM geography is required only by results that use the measurement: SPM thresholds and poverty always require it, the ordinary resource outputs never do, and the SPM unit's capped housing subsidy and everything downstream of it require it for units allocated housing assistance.
- Regenerated three US household snapshots for two located country changes: the BLS CPI-U actuals refresh that uprates school meal reimbursement rates, and the California standard deduction whose uprating metadata was un-frozen.
- Regenerated the US model-version surface snapshot for the pinned country and data package.
- Regenerated the US single-adult-no-income snapshot for the SNAP ABAWD work-requirement changes, and noted that omitting weekly_hours_worked_before_lsr now reads as zero hours.
- Certify the US populace data release `populace-us-2024-spm-20260915` (populace_us_2024, policyengine-us 2.2.1) into the PolicyEngine bundle manifest.
- Repin the US bundle, registry lock and TRACE sidecars onto policyengine-us 2.2.1, the build-time model the certified data release records. The certified microdata is byte-identical to the superseded `populace-us-2024-spm-20260909` release.

### Fixed

- Recognise the `microcosm-data` producer name and the `evidence` artifact kind when certifying a US data release, so source-enrichment releases keep the per-artifact reachability check and pin their release-directory sidecars at paths that resolve.
- Require complete authenticated bundle provenance and a registry-only, version-consistent lockfile before automatic release publication.
- Preserve native entity ID alignment across input/output tables, reject malformed
  group IDs, and retain partial SPM selection semantics through JSON round trips.
  Validate managed SPM settings before dataset materialization, preserve
  dependency-light bundle bootstrap, and enforce published measurement pins in
  the release workflow. Authenticate candidate import sources and correct the
  measurement serialization example.
- Load native US pandas HDF datasets that store only calibrated household weights by mapping missing person and entity weights through native membership IDs in memory, preserving source files and supplied weights.
- Accept the repository-bundle TRACE emission context and validate all generated country TROs against the packaged schema before writing bundle sidecars.
- Corrected the SPM receipt storage comment, which justified the H5 dataset by an HDF5 attribute-size limit that the supported h5py range does not have.
- Pinned the uv release in every CI `setup-uv` step and regenerated the lock with it, so the Versioning lock refresh reproduces the reviewed dependency graph instead of failing on resolver-version marker rewrites.


## [5.3.1] - 2026-09-10

### Fixed

- Pin the compatible SPM calculator in US model extras and bundle installation requirements while preserving the certified model and dataset versions.


## [5.3.0] - 2026-08-30

### Added

- Belgium pilot: add an Axiom-backed model over Microcosm-BE entity tables with content-bound RuleSpec/engine provenance, separately labeled data and policy periods, metadata-preserving HDF5 round trips, nonuniform calibrated-weight coverage, and in-memory outputs that cannot overwrite their inputs.


## [5.2.0] - 2026-08-29

### Added

- Expose variable period, unit, quantity type, references, applicability, numeric bounds, period-size behavior, and sanitized country metadata on the public `Variable` model. Exclude empty organizational nodes from the public parameter catalogue.


## [5.1.0] - 2026-08-29

### Changed

- PolicyEngine.py now exposes one `materialize_dataset` entry point for
  bundle-managed datasets, explicit Hugging Face URIs, and explicit local paths.
  Managed datasets are reused or downloaded from the exact repository type,
  immutable revision, and SHA-256 recorded in the release bundle; the other two
  inputs remain opt-in.

### Removed

- Removed the legacy dataset-specific GCS downloader and its direct dependencies,
  the public `resolve_local_managed_dataset_source` export, and the former
  `policyengine.provenance.dataset_sources.materialize_dataset_source` function.
  Use `policyengine.provenance.materialize_dataset` for bundle-managed datasets,
  explicit Hugging Face references, and explicit local files. The separate UK
  geography asset implementation is unchanged.


## [5.0.4] - 2026-08-27

### Fixed

- Fixed `Parameter.parameter_values` to return oldest-first, non-overlapping
  histories with inclusive end dates instead of reversed intervals derived from
  PolicyEngine Core's newest-first storage.


## [5.0.3] - 2026-08-21

### Changed

- Certify the UK populace data release `policyengine-uk-data-1.56.16` (enhanced_frs_2024_25, policyengine-uk 2.90.2) into the PolicyEngine bundle manifest.

### Fixed

- Update the certified bundle to policyengine-uk 2.90.2 (Universal Credit deductions: Fair Repayment Rate cap, protected floor and abolition reform levers) and policyengine-core 3.30.1.
- Update the certified PolicyEngine bundle pins.


## [5.0.2] - 2026-08-14

### Fixed

- Fixed broken README links (Documentation core-concepts pages and CONTRIBUTING.md), added a CONTRIBUTING.md contributor guide, and fixed JOSS paper rendering (duplicated figure caption prefix and BibTeX institution fields split on 'and').


## [5.0.1] - 2026-07-28

### Changed

- Certify the US populace data release `populace-us-2024-buildp-sparse-rmloss100-cae8640-20260728T011454Z` (populace_us_2024, policyengine-us 1.764.6) into the PolicyEngine bundle manifest.


## [5.0.0] - 2026-07-27

### Breaking changes

- Changed default decile-impact calculations to household net income and person-weighted household groups, excluded invalid computed-income values from reported deciles, preserved explicit selection of equivalised HBAI net income, made relative changes compare weighted group means, calculated overall intra-decile results directly from the included population, and preserved empty-group values as JSON-safe nulls in collection DataFrame records.


## [4.22.3] - 2026-07-24

### Changed

- Repin the US local-area overlay (`populace_us_2024_acs_local`) to the buildo-acs-local release built on the certified Build O lineage: consumer-loadable bytes, 4,461-target local surface, immutable tag, default resolution unchanged.


## [4.22.2] - 2026-07-23

### Changed

- Certify the US populace data release `populace-us-2024-buildo-sparse-rmloss100-22bd902-20260722T232627Z` (populace_us_2024, policyengine-us 1.764.6) into the PolicyEngine bundle manifest.


## [4.22.1] - 2026-07-22

### Changed

- Certify the US populace data release `populace-us-2024-buildn-sparse-rmloss100-c3e378a-20260722T010408Z` (populace_us_2024, policyengine-us 1.764.6) into the PolicyEngine bundle manifest.


## [4.22.0] - 2026-07-20

### Added

- Add `RegionGroupStrategy`, a scoping strategy that runs one simulation over the union of several row-filter regions (e.g. multiple whole states), and refactor the household filter into a reusable `matching_household_ids` / `filter_dataset_by_household_ids` pair keyed on the stable `household_id`. This enables map-reduce national simulations that reconstruct exact whole-population results from parallel region-group runs.


## [4.21.1] - 2026-07-17

### Changed

- Certify the US populace data release `populace-us-2024-buildm-sparse-rmloss100-98bf731-20260717T075101Z` (populace_us_2024, policyengine-us 1.764.6) into the PolicyEngine bundle manifest.


## [4.21.0] - 2026-07-12

### Added

- Add named, non-default access to the US Populace local-area dataset (`populace_us_2024_acs_local`) through a `dataset_overlays` bundle-manifest section that resolves by name to its own pinned, sha-verified release revision, never changes default resolution, and survives re-certification. Includes a Build M US Populace certification runbook.


## [4.20.4] - 2026-07-10

### Changed

- Certify the US populace data release `populace-us-2024-buildj-sparse-rmloss100-75d5add-20260710T094201Z` (populace_us_2024, policyengine-us 1.764.6) into the PolicyEngine bundle manifest.


## [4.20.3] - 2026-07-09

### Fixed

- Point the post-release consumer dispatch at the renamed `policyengine-sim-api` repository (formerly `policyengine-api-v2`). The stale name made `create-github-app-token` fail with a 422 ("repository does not exist or is not accessible"), so the `Open consumer update PRs` job died before dispatching `policyengine-release` and no downstream version-bump PRs were opened.


## [4.20.2] - 2026-07-09

### Fixed

- Upgrade `policyengine-core` to 3.30.0. This enforces formula-time determinism with a static check at variable registration instead of a runtime monkeypatch of the process-global `numpy.random`, fixing intermittent, misattributed `NonDeterministicFormulaError`s that could be raised when building or running many simulations concurrently in one process (policyengine-core#518). It also corrects `Reform.from_dict` bare-date period semantics (policyengine-core#510). The pinned country packages already allow `policyengine-core>=3.26.0` and are randomness-clean, so no country-package bump is required.


## [4.20.1] - 2026-07-09

### Changed

- Certify the US populace data release `populace-us-2024-buildi-sparse-rmloss100-6e8e929-20260709T034135Z` (populace_us_2024, policyengine-us 1.764.6) into the PolicyEngine bundle manifest.


## [4.20.0] - 2026-07-07

### Added

- Partition US policy reform budgetary impact into federal, state, and unattributed shares via `BudgetaryImpact` on `PolicyReformAnalysis` and the standalone `calculate_budgetary_impact` helper. `total` combines the change in `household_tax` and `household_benefits` with the change in the shared-funding health-program government cost (Medicaid FMAP, CHIP eFMAP, and Medicare Savings Programs), which `household_benefits` excludes by default — guarded against double-counting when `gov.simulation.include_health_benefits_in_net_income` is enabled. `federal` and `state` attribute the cleanly-assignable pieces (`income_tax` + `employee_payroll_tax` − `federal_benefit_cost`; `state_income_tax` − `state_benefit_cost`), and `unattributed` carries the residual so reforms to 100%-federal programs such as SSI or SNAP and to shared-funding health programs both surface instead of silently reading as near-zero totals. `economic_impact_analysis` materializes the `federal_benefit_cost` / `state_benefit_cost` aggregates automatically.


## [4.19.0] - 2026-07-07

### Added

- Expose axes in the US and UK household calculator helpers.
- Add `policyengine zenodo-mirror <country>`, which deposits a certified release's certification record (bundle manifest, bundle TRACE TRO, data release manifest) on Zenodo for preservation and returns `PreservationMirror` entries, refusing dataset bytes from private source repos; the bundle TRO now surfaces a release's preservation DOI as `pe:preservationDoi` when the data release manifest records one.


## [4.18.11] - 2026-07-07

### Changed

- Extracted the duplicated US and UK program-statistics validation and build logic into shared `validate_program_statistics_config` and `build_program_statistics` helpers in `policyengine.outputs.program_statistics`.

### Fixed

- Add a full-wrapper regression test covering `managed_microsimulation` with a plain local dataset path and `allow_unmanaged=True` (the #415 scenario, resolved by #442).
- Open-ended parametric reforms (`end_date=None`, including all flat-dict reforms) now apply from their start date onward in microsimulation runs instead of only within the start year. Open-ended values are serialised with explicit period stops, each clipped at the next-later value of the same parameter.


## [4.18.10] - 2026-07-06

### Changed

- Notify consumer repositories (policyengine-api, policyengine-api-v2) after each PyPI release via a policyengine-release repository dispatch, so they open version-bump PRs without polling PyPI.


## [4.18.9] - 2026-07-02

### Fixed

- Datasets no longer auto-save on construction. Persistence is now always explicit via `save()`, and `Dataset.filepath` is optional so in-memory / region-scoped copies can exist without a disk destination. Region scoping previously built a filtered copy that reused its source file's path, and construction silently truncated that shared file — corrupting subsequent simulations that reused the same dataset file (e.g. state-by-state runs in a reused worker container). `run()` now loads the input dataset from disk only when the caller did not already supply in-memory data.


## [4.18.8] - 2026-07-01

### Changed

- Certify the US populace data release `populace-us-2024-sparse-l0-refit-57k-71a0887-national-only-20260701` (populace_us_2024, policyengine-us 1.752.2) into the PolicyEngine bundle manifest.


## [4.18.7] - 2026-06-30

### Changed

- Certify the US populace data release `populace-us-2024-f0af251-703bd81a565c-20260620T201958Z` (populace_us_2024, policyengine-us 1.729.0) into the PolicyEngine bundle manifest.

### Fixed

- Update the US model surface snapshot for the smaller default Populace bundle.


## [4.18.6] - 2026-06-28

### Changed

- Use the certified national Populace US dataset for state and congressional-district regions via row filters, and stop vendoring derived Populace area H5 slices into the PolicyEngine bundle manifest.


## [4.18.5] - 2026-06-27

### Changed

- Certify the US populace data release `populace-us-2024-cd-concept-budget-dbbdcec-512e-b2500-r2-20260627T022640Z` (populace_us_2024, policyengine-us 1.745.0) into the PolicyEngine bundle manifest.


## [4.18.4] - 2026-06-26

### Changed

- Certify the US populace data release `populace-us-2024-formula-owned-fix-a56aefd-capgains-b2500-20260626T122636Z` into the PolicyEngine bundle manifest and pin US runtime dependencies to `policyengine-us==1.745.0` and `policyengine-core==3.28.0`.


## [4.18.3] - 2026-06-25

### Changed

- Certify the US populace data release `populace-us-2024-f0af251-703bd81a565c-20260620T201958Z` (populace_us_2024, policyengine-us 1.729.0) into the PolicyEngine bundle manifest, including inherited state datasets from policyengine-us-data 1.115.5.


## [4.18.2] - 2026-06-23

### Fixed

- Keep bundle release sidecar files out of the PyPI upload directory during publication.


## [4.18.1] - 2026-06-23

### Fixed

- Stop treating `policyengine-us-data` as an installable package in the certified bundle scaffold.


## [4.18.0] - 2026-06-23

### Added

- Add PolicyEngine bundle metadata and CLI support for installing, inspecting, and verifying a cited package-plus-dataset release.


## [4.17.11] - 2026-06-20

### Changed

- Certify the US data release `populace-us-2024-f0af251-703bd81a565c-20260620T201958Z` (populace_us_2024, policyengine-us 1.729.0) directly from its data release manifest.


## [4.17.10] - 2026-06-19

### Changed

- Certify the UK Populace data release `populace-uk-2023-dd68c73-4aa4b14-20260619T023711Z` as the default UK dataset.


## [4.17.9] - 2026-06-18

### Changed

- Certify the US data release `populace-us-2024-c86a631-6e1bcd0271a5-20260619T002242Z` (populace_us_2024, policyengine-us 1.729.0) directly from its data release manifest.


## [4.17.8] - 2026-06-18

### Changed

- Update the certified US Populace dataset to the incumbent-improved 2024 release.


## [4.17.7] - 2026-06-17

### Fixed

- Restore the previous US Populace default dataset and reject Populace releases whose critical fiscal calibration targets miss certification tolerances.


## [4.17.6] - 2026-06-17

### Changed

- Refresh the bundled US Populace release manifest to the 2026-06-17 certified build.


## [4.17.5] - 2026-06-16

### Fixed

- Certify the Populace-US data release `populace-us-2024-a912aea-76666318a202-20260616T175345Z` and keep data-only release refreshes aligned with release-scoped diagnostics artifacts.


## [4.17.4] - 2026-06-16

### Changed

- Certify the US data release `populace-us-2024-f32c2e5-0c38bc47db89-20260616T124451Z` (populace_us_2024, policyengine-us 1.729.0) directly from its data release manifest.


## [4.17.3] - 2026-06-15

### Changed

- Certify the US data release `populace-us-2024-0cdbb27-c239dfe51c11-20260615T201302Z` (populace_us_2024, policyengine-us 1.729.0) directly from its data release manifest.


## [4.17.2] - 2026-06-15

### Changed

- Require Populace-US data certification to verify the supplemental source-coverage release file before vendoring a release manifest.


## [4.17.1] - 2026-06-14

### Changed

- Refresh the bundled US model pin to policyengine-us 1.726.0 and teach the release-bundle refresh helper to fetch data-release manifests from Hugging Face dataset repos.


## [4.17.0] - 2026-06-14

### Added

- `Simulation.write_run_record(directory)` writes a self-contained, citable run record (reform, input, and results payloads, the certified bundle TRO, and a per-run TRACE TRO binding them by sha256), and `policyengine trace-tro-verify` fetches and rehashes every artifact a TRO claims — offline-capable for run-record directories.

### Changed

- Updated the TRACE case study with a June 2026 status section covering shipped TRO tooling (bundle TROs via #401, populace build TROs, run records #403, trace-tro-verify, Zenodo mirroring #405).


## [4.16.2] - 2026-06-12

### Changed

- Certify country data releases directly from their Hugging Face release manifests (`scripts/certify_data_release.py`), replacing the policyengine-bundles import flow. The vendored US manifest is regenerated through the new path (byte-identical apart from the certification source strings), and the vendored bundle archive copies are no longer shipped.


## [4.16.1] - 2026-06-12

### Changed

- Import PolicyEngine bundle 4.16.0: the `populace-data` release manifest (`populace_us_2024` built from primary sources) replaces `policyengine-us-data` as the certified US data release, with policyengine-us 1.723.0 and policyengine-core 3.27.1. Dataset references and region datasets now honor per-artifact repo pins so inherited datasets keep resolving from their original repos.


## [4.16.0] - 2026-06-11

### Added

- Support dataset-type Hugging Face repos in dataset materialization (retry with repo_type=dataset before surfacing the original failure).


## [4.15.0] - 2026-06-10

### Added

- Add schema-v2 `policyengine-bundles` archive import support for future bundle-driven release updates.


## [4.14.3] - 2026-06-08

### Changed

- Refresh the bundled US release manifest to policyengine-us 1.722.4.


## [4.14.2] - 2026-06-07

### Changed

- Reverted the certified US dataset to Enhanced CPS (`policyengine-us-data` 1.115.5, `policyengine-us` 1.715.2). The microplex MP 2cdd45d artifact promoted in 4.14.1 loses to production eCPS on a correctly-scored target surface (full PE-native loss 0.0428 vs 0.0266; eCPS wins 2334 of 2809 targets) and is 14–49× worse on income components.


## [4.14.1] - 2026-06-05

### Changed

- Update the bundled US release manifest to the MP/eCPS 2024 `enhanced_cps_2024` artifact.


## [4.14.0] - 2026-06-04

### Added

- Add a verified importer for vendoring release assets from `policyengine-bundles`.


## [4.13.1] - 2026-06-01

### Changed

- Refresh the bundled US release manifest to policyengine-us 1.715.2 and require explicit data-release compatibility assertions when refreshing bundles across model versions.


## [4.13.0] - 2026-06-01

### Added

- Add AI-facing release-bundle guidance for single-country refreshes and compatibility fallbacks.


## [4.12.1] - 2026-05-30

### Fixed

- Restore runtime loading for `gs://` dataset URIs and materialize remote
  datasets before handing them to country package microsimulations.


## [4.12.0] - 2026-05-28

### Added

- Added opt-in macro cliff impact outputs for US and UK reform analyses.


## [4.11.0] - 2026-05-23

### Added

- Added JOSS paper (paper.md and paper.bib) for submission to the Journal of Open Source Software.

### Fixed

- Fixed AttributeError in `examples/paper_repro_uk.py` (`programme_statistics` -> `program_statistics`).


## [4.10.0] - 2026-05-21

### Added

- UK constituency and local-authority output helpers can now resolve standard geography files locally or download them from GCS by default.

### Fixed

- Align the pull-request changelog check with Towncrier's post-merge fragment discovery and add model-neutral AI PR guidance.


## [4.9.2] - 2026-05-20

### Changed

- Update the bundled UK release to calibrated fuel-duty litres.


## [4.9.1] - 2026-05-20

### Changed

- Update the bundled US model and enhanced CPS data release while preserving explicitly versioned dataset entries.


## [4.9.0] - 2026-05-19

### Added

- - Add a legacy-compatible labor-supply response output for US and UK macro analyses.


## [4.8.1] - 2026-05-19

### Changed

- Add UK program-statistics rows for fuel duty, state pension, employer National Insurance, and tax credits.


## [4.8.0] - 2026-05-19

### Added

- Add UK wealth-decile impact outputs and integration coverage for economic impact analysis.


## [4.7.0] - 2026-05-18

### Added

- Add ``policyengine.derivations`` for per-variable computation explanations: ``derive(simulation, variable, period)`` returns a structured ``Derivation`` (with pruned trace and top-level contributions); ``narrate(derivation)`` optionally hands it to an LLM for a plain-prose walkthrough.


## [4.6.0] - 2026-05-18

### Added

- Added the US long-run managed dataset bundle.

### Fixed

- Refresh US long-term dataset hash pins from data release manifests.


## [4.5.1] - 2026-05-16

### Changed

- Updated the bundled US release manifest to policyengine-us 1.691.10 and policyengine-us-data 1.115.3.


## [4.5.0] - 2026-05-16

### Added

- Add metadata-aware loading for pre-built long-term US projected datasets.


## [4.4.4] - 2026-05-13

### Changed

- Update the bundled US release to policyengine-us 1.691.3 and policyengine-us-data 1.113.1.


## [4.4.3] - 2026-05-11

### Changed

- Derive US program-statistics entity from variable metadata instead of duplicating it in the program list.
- Update the bundled US release to policyengine-us 1.690.7 and refresh data provenance metadata.


## [4.4.2] - 2026-05-09

### Fixed

- Point the bundled US data release manifest at a revision that certifies policyengine-core 3.26.1 compatibility.


## [4.4.1] - 2026-05-09

### Fixed

- Preserve core-package compatibility metadata when parsing data release manifests, and deploy the Quarto documentation output from the correct `_site` directory.


## [4.4.0] - 2026-05-09

### Added

- Extended `DataReleaseManifest` with optional preservation-mirror fields. Added a `PreservationMirror` model (kind, url, optional doi / sha256 / deposited_at), a `preservation_mirrors` list on each `DataReleaseArtifact`, and a top-level `preservation_dois` list on the manifest. Back-compatible: all new fields have defaults, and pre-existing manifests continue to validate. Populated by release pipelines that mirror artifacts to Zenodo or another preservation-grade host; addresses PolicyEngine/policyengine-us-data#810.
- Added `docs/trace-case-study.md`, a working draft describing the PolicyEngine TRACE use case for Lars Vilhuber (AEA Data Editor) and the TRACE project team. Covers which PolicyEngine surfaces warrant institutional certification, the precise claims a TRO lets us make, UK data as the strongest case, the three concrete workstreams (us-data build TROs, policyengine-api webapp-run TROs, policyengine-app "Cite this result" UI), and open questions we want feedback on.

### Changed

- Updated GitHub Actions workflows for Node 24-compatible action runtimes.
- Updated the bundled UK release to policyengine-uk 2.88.14 and policyengine-uk-data 1.55.5.
- Bump the bundled US model pin to policyengine-us 1.687.0.

### Fixed

- Country model imports now work without network access when the bundled release manifest already certifies the installed country package version. Hugging Face release-manifest transport failures fall back to bundled data certification only when the runtime model version and data build fingerprint gates still match.
- Sync bundled release manifest bundle IDs and `policyengine_version` fields during release version bumps.
- Two small follow-ups surfaced by the v4 audit:

  - ``Simulation.save()`` now raises a helpful ``ValueError`` when ``output_dataset`` is still ``None`` (run or ensure was never called), instead of the raw ``AttributeError: 'NoneType' object has no attribute 'save'``.
  - New ``scripts/check_data_staleness.py`` prints a one-line verdict per country comparing the bundled release manifest's pinned model version against the installed country package; exits non-zero when any country is stale. Drop into CI to get automated "bundle is behind" alerts without waiting for a human to notice.

  Also clarified the ``load()`` docstring: ``created_at``/``updated_at`` are filesystem ``ctime``/``mtime`` approximations, not a true round-trip of the original timestamps.


## [4.3.1] - 2026-04-21

### Changed

- Migrated TRACE TRO emission from the prerelease TROv namespace `https://w3id.org/trace/2023/05/trov#` to the canonical `https://w3id.org/trace/trov/0.1#`. This aligns policyengine.py with policyengine-us-data (which already uses the canonical namespace per us-data PR #746), so both sides can share SHACL validators and TROs emitted by either side validate against the same vocabulary. Fixes #313.


## [4.3.0] - 2026-04-20

### Added

- Added `policyengine.provenance.refresh_release_bundle`. Given a country and optional new model/data versions, the helper fetches the updated PyPI wheel metadata + HF dataset sha256, rewrites `data/release_manifests/{country}.json` and the matching extra pin in `pyproject.toml`, and (optionally) regenerates the bundle's TRACE TRO sidecar. A thin `scripts/refresh_release_bundle.py` wrapper exposes the library function as a CLI for release engineers. Unit-tested offline via mocked PyPI/HF responses.


## [4.2.1] - 2026-04-20

### Changed

- Rewrite docs content for the v4 API: separate pages per task (households, reforms, microsim, outputs, impact analysis, regions), updated code samples against real output classes and `Simulation` dict reforms.


## [4.2.0] - 2026-04-20

### Added

- Added ``policyengine.graph`` — a static-analysis-based variable dependency graph for PolicyEngine source trees. ``extract_from_path(path)`` walks a directory of Variable subclasses, parses formula-method bodies for ``entity("<var>", period)`` and ``add(entity, period, [list])`` references, and returns a ``VariableGraph``. Queries include ``deps(var)`` (direct dependencies), ``impact(var)`` (transitive downstream), and ``path(src, dst)`` (shortest dependency chain). No runtime dependency on country models — indexes ``policyengine-us`` (4,577 variables) in under a second.


## [4.1.1] - 2026-04-20

### Fixed

- Fixed `Simulation.extra_variables` being silently ignored on the US and UK microsim paths. The field is declared on the base `Simulation` and honored by the household calculator, but the country `run()` methods previously only iterated `self.entity_variables` — extras passed via `Simulation(extra_variables={...})` never reached the output dataset. Both country paths now route through a shared `MicrosimulationModelVersion.resolve_entity_variables` helper that merges defaults with extras, dedupes overlapping entries, and validates entity keys + variable names with close-match suggestions. Closes #303.
- Fixed structural-reform propagation in the US microsim path. `Simulation(policy={"gov.contrib.ctc.*": ...})` previously crashed at `.ensure()` with `AttributeError: 'NoneType' object has no attribute 'entity'` because `_build_simulation_from_dataset` instantiated entities against the module-level `policyengine_us.system` (no reform applied) instead of `microsim.tax_benefit_system` (reform applied). Published external reforms that activate all three `gov.contrib.ctc.*.in_effect` gates (e.g., app.policyengine.org policy 94589) now run end-to-end through `pe.us.economic_impact_analysis`.


## [4.1.0] - 2026-04-20

### Added

- ``Simulation(policy={...})`` and ``Simulation(dynamic={...})`` now accept the same flat ``{"param.path": value}`` / ``{"param.path": {date: value}}`` dict that ``pe.{uk,us}.calculate_household(reform=...)`` accepts. Dicts are compiled to full ``Policy`` / ``Dynamic`` objects on construction using the ``tax_benefit_model_version`` for parameter-path validation and ``dataset.year`` for scalar effective-date defaulting. Removes the last place where population microsim required building ``Parameter`` / ``ParameterValue`` by hand.
- **BREAKING (v4):** Collapse the household-calculator surface into a
  single agent-friendly entry point, ``pe.us.calculate_household`` /
  ``pe.uk.calculate_household``.

  New public API:

  - ``policyengine/__init__.py`` populated with canonical accessors:
    ``pe.us``, ``pe.uk``, ``pe.Simulation`` (replacing the empty top-level
    module). ``import policyengine as pe`` now gives you everything a
    new coding session needs to reach in one line.
  - ``pe.us.calculate_household(**kwargs)`` and ``pe.uk.calculate_household``
    take flat keyword arguments (``people``, per-entity overrides,
    ``year``, ``reform``, ``extra_variables``) instead of a pydantic
    input wrapper.
  - ``reform=`` accepts a plain dict: ``{parameter_path: value}`` or
    ``{parameter_path: {effective_date: value}}``. Compiles internally.
  - Returns :class:`HouseholdResult` (new) with dot-access:
    ``result.tax_unit.income_tax``, ``result.household.household_net_income``,
    ``result.person[0].age``. Singleton entities are
    :class:`EntityResult`; ``person`` is a list of them. ``to_dict()``
    and ``write(path)`` serialize to JSON.
  - ``extra_variables=[...]`` is now a flat list; the library dispatches
    each name to its entity by looking it up on the model.
  - Unknown variable names (in ``people``, entity overrides, or
    ``extra_variables``) raise ``ValueError`` with a ``difflib`` close-match
    suggestion and a paste-able fix hint.
  - Unknown dot-access on a result raises ``AttributeError`` with the
    list of available variables plus the ``extra_variables=[...]`` call
    that would surface the requested one.

  Removed (v4 breaking):

  - ``USHouseholdInput`` / ``UKHouseholdInput`` / ``USHouseholdOutput`` /
    ``UKHouseholdOutput`` pydantic wrappers.
  - ``calculate_household_impact`` — the name was misleading (it
    returned levels, not an impact vs. baseline). Reserved for a future
    delta function.
  - The bare ``us_model`` / ``uk_model`` label-only singletons; each
    country module now exposes ``.model`` pointing at the real
    ``TaxBenefitModelVersion`` (kept ``us_latest`` / ``uk_latest``
    aliases for compatibility with any in-flight downstream code).

  New internal module:

  - ``policyengine.tax_benefit_models.common`` — ``compile_reform``,
    ``dispatch_extra_variables``, ``EntityResult``, ``HouseholdResult``
    shared by both country implementations.

### Changed

- Extracted shared `MicrosimulationModelVersion` base class in `policyengine.tax_benefit_models.common`. Country subclasses now declare class-level metadata (`country_code`, `package_name`, `group_entities`) and implement a handful of thin hooks; `run()` stays per-country. Byte-level snapshot tests verify zero output drift.
- Documentation refreshed for the v4 agent-first surface. README, `core-concepts`, `economic-impact-analysis`, `country-models-{uk,us}`, `regions-and-scoping`, `examples`, and `dev` now lead with `pe.uk.*` / `pe.us.*` entry points and flat-kwarg `calculate_household` usage. Removed leftover docs for the dropped `filter_field`/`filter_value` simulation fields. `examples/household_impact_example.py` rewritten against the v4 API.
- **BREAKING (v4):** Separate the provenance layer from the core
  value-object layer.

  - ``policyengine/core/release_manifest.py`` → ``policyengine/provenance/manifest.py``
  - ``policyengine/core/trace_tro.py`` → ``policyengine/provenance/trace.py``
  - New ``policyengine.provenance`` package re-exports the public
    surface (``get_release_manifest``, ``get_data_release_manifest``,
    ``build_trace_tro_from_release_bundle``, ``build_simulation_trace_tro``,
    ``serialize_trace_tro``, ``canonical_json_bytes``,
    ``compute_trace_composition_fingerprint``, etc.).
  - ``policyengine.core`` no longer re-exports provenance types.
    ``policyengine.core`` shrinks to value objects only (Dataset,
    Variable, Parameter, Policy, Dynamic, Simulation, Region,
    TaxBenefitModel, TaxBenefitModelVersion, scoping strategies).
  - ``import policyengine.core.scoping_strategy`` no longer imports
    ``h5py`` at module load; the weight-replacement code path
    lazy-imports it. ``import policyengine.outputs.constituency_impact``
    and ``import policyengine.outputs.local_authority_impact`` do the
    same.
  - Migration for downstream: replace
    ``from policyengine.core import DataReleaseManifest`` (et al.)
    with ``from policyengine.provenance import DataReleaseManifest``.
    The country-module imports in internal code (``tax_benefit_models/{us,uk}/model.py``
    and ``datasets.py``) are already updated.


## [3.7.0] - 2026-04-19

### Removed

- Pre-launch cleanup — remove dead code and drop `plotly` from the core dependency set:

  - Delete `policyengine.tax_benefit_models.us` and `policyengine.tax_benefit_models.uk` module shims. Python resolves the package directory first, so the `.py` shims were always shadowed; worse, both attempted to re-export `general_policy_reform_analysis` which is not defined anywhere, making `from policyengine.tax_benefit_models.us import general_policy_reform_analysis` raise `ImportError` at runtime.
  - Delete `_create_entity_output_model` plus the `PersonOutput` / `BenunitOutput` / `HouseholdEntityOutput` factory products in `policyengine.tax_benefit_models.uk.analysis` — built via `pydantic.create_model` but never referenced anywhere in the codebase.
  - Delete `policyengine.core.DatasetVersion` (only consumer was an `Optional` field on `Dataset` that was never set, and the `policyengine.core` re-export).
  - Move `plotly>=5.0.0` from the base install to a new `policyengine[plotting]` extra. Only `policyengine.utils.plotting` uses it, and that module is itself only used by the `examples/` scripts. The package now imports cleanly without `plotly`.
- **BREAKING (v4):** Remove the legacy `filter_field` / `filter_value`
  fields from `Simulation` and `Region`, the `_auto_construct_strategy`
  model validator that rewrote them into a `RowFilterStrategy`, and the
  `_filter_dataset_by_household_variable` methods they fed on both
  country models. All scoping now flows through `scoping_strategy:
  Optional[ScopingStrategy]`. `Region.requires_filter` becomes a derived
  property (`True` iff `scoping_strategy is not None`). The sub-national
  region factories (`countries/us/regions.py`, `countries/uk/regions.py`)
  construct `scoping_strategy=RowFilterStrategy(...)` /
  `WeightReplacementStrategy(...)` directly. Callers that previously
  passed `filter_field="place_fips", filter_value="44000"` now pass
  `scoping_strategy=RowFilterStrategy(variable_name="place_fips",
  variable_value="44000")`.


## [3.6.0] - 2026-04-18

### Added

- `certify_data_release_compatibility` now accepts full PEP 440 version
  specifiers (`>=1.637.0,<2.0.0`, `~=1.637`, etc.) in a data release
  manifest's `compatible_model_packages`, not only `==X.Y.Z`. This lets
  the US data package declare a range of compatible `policyengine-us`
  versions when the `data_build_fingerprint` is known to be stable
  across them, avoiding the need to regenerate the dataset for every
  model patch release. Adds `packaging>=23.0` as a direct dependency.
- TRACE TRO hardening: bundle TROs now hash the country model wheel (read from
  `PackageVersion.sha256` when present, otherwise fetched from PyPI), use HTTPS
  artifact locations, carry structured `pe:*` certification fields and GitHub
  Actions attestation metadata, and are validated in CI against a shipped JSON
  Schema. Adds a `policyengine trace-tro` CLI, per-simulation TROs through
  `policyengine.results.build_results_trace_tro` / `write_results_with_trace_tro`,
  and restores the `TaxBenefitModelVersion.trace_tro` property and
  `policyengine.core` re-exports that were dropped in #276.

### Changed

- TRACE TRO emission now conforms to the public TROv 2023/05 vocabulary:
  switched namespace to `https://w3id.org/trace/2023/05/trov#`, flattened
  `trov:hash` nodes to the native `trov:sha256` property, renamed
  `trov:path`→`trov:hasLocation` and the inverse pointer on ArtifactLocation
  to `trov:hasArtifact`, corrected `TrustedResearchSystem`→`TransparentResearchSystem`
  and `TrustedResearchPerformance`→`TransparentResearchPerformance`, and replaced
  the locally-invented `ArrangementBinding` chain with
  `trov:accessedArrangement` as used by the published trov-demos. Every TRO
  now carries `pe:emittedIn` (`"local"` or `"github-actions"`) so a verifier
  can distinguish a CI-emitted TRO from a laptop rebuild. Per-simulation TROs
  accept a `bundle_tro_url` that is recorded as `pe:bundleTroUrl`, letting a
  verifier independently fetch and re-hash the bundle to detect a forged
  reference. The composition fingerprint now joins hashes with `\n` to
  prevent hex-length concatenation collisions. Adds `policyengine
  trace-tro-validate` CLI, removes the broken `--offline` flag, wires
  `scripts/generate_trace_tros.py` into the `Versioning` CI job so bundled
  TROs ship with every release, inlines the real model wheel sha256 on
  `us.json`/`uk.json`, and cleans up the dead `DataReleaseArtifact.https_uri`
  / `_data_release_manifest_url` helpers.
- Bump the bundled US release manifest to `policyengine-us==1.653.3` (from
  1.647.0) to unblock downstream projects that want to pin the latest
  working model version through `policyengine.py`. The dataset stays at
  `policyengine-us-data==1.73.0` (the latest US data release tagged on
  Hugging Face); certification is now
  `matching_data_build_fingerprint` with `built_with_model_version`
  recording the 1.647.0 that actually produced the data. Both bundled
  manifests (`us.json`, `uk.json`) update `policyengine_version` and
  `bundle_id` to 3.5.0 to match the current package version.


## [3.5.0] - 2026-04-18

### Added

- Support Python 3.9–3.12 (in addition to 3.13–3.14). PEP 604 `X | Y` annotations (evaluated at runtime by pydantic) are rewritten as `Optional[X]` / `Union[X, Y]`; `StrEnum` (3.11+) is replaced with `class Foo(str, Enum)`; PEP 695 generic class syntax in `core/cache.py` and `core/output.py` is rewritten using `typing.TypeVar` + `typing.Generic`. Ruff and mypy target versions dropped to py39. Requires `policyengine-us==1.602.0+` and `policyengine-uk==2.74.0+` from the `[us]`/`[uk]`/`[dev]` extras to also support 3.9/3.10.

### Changed

- Point CONTRIBUTING.md at the shared PolicyEngine contribution guide (https://github.com/PolicyEngine/.github) and trim the per-repo file to commands, repo-specific conventions, and anti-patterns. Removes the stale `changelog_entry.yaml` / `make changelog` instructions.
- Change the installed-vs-manifest country-model version check from a hard `ValueError` to a `UserWarning`. Calculations now run against whatever country-model version is installed; downstream code that cares about exact pinning can still inspect `model.release_manifest`. This stops routine country-model patch bumps from breaking `UKTaxBenefitModel`/`USTaxBenefitModel` instantiation in callers that pin `policyengine` but resolve `policyengine-uk`/`policyengine-us` via `>=`.

### Fixed

- Bump pinned country-model versions in `[us]`, `[uk]`, and `[dev]` extras, and the corresponding bundled release manifests, to versions that support Python 3.9, include the breakdown-range fixes required by the stricter validator in policyengine-core 3.24.0+, and ship with policyengine-core>=3.24.1. Previously `policyengine-us==1.602.0` and `policyengine-uk==2.74.0` were stale pins that no longer installed cleanly under modern core. Data-package pins (`policyengine-us-data==1.73.0`, `policyengine-uk-data==1.40.4`) are unchanged — the bumped model versions read the same dataset artefacts as before.
- Bump `policyengine_core` minimum to `>=3.25.0`. Includes the `set_input` preservation fix from PolicyEngine/policyengine-core#475 that restores UK household-impact calculations after `apply_reform` (#1628). All 11 `tests/test_household_impact.py` cases pass on the new pin.


## [3.4.5] - 2026-04-16

### Changed

- Added managed release-bundle runtime enforcement for bundled US and UK microsimulations, including manifest-backed dataset pinning and runtime bundle metadata.


## [3.4.4] - 2026-04-13

### Changed

- Add TRACE TRO export helpers for certified runtime bundles and expose them through `policyengine.core`.


## [3.4.3] - 2026-04-13

### Fixed

- Fix the release versioning workflow so it bumps from the highest known released version instead of regressing to a stale version from `pyproject.toml`.


## [3.4.1] - 2026-04-13

### Changed

- Add certified bundle metadata that records runtime model pins alongside build-time data artifact provenance and compatibility fingerprints.


## [3.4.2] - 2026-04-12

### Changed

- Align the bundled UK release manifest with the pinned `policyengine-uk` package version and updated data package revisions.


## [3.4.1] - 2026-04-09

### Fixed

- Fixed the UK paper reproduction workflow so the checked-in example runs on Python 3.14 and the associated analysis helpers handle that path cleanly.


## [3.4.0] - 2026-04-08

### Added

- Add winner, loser, and no-change percentages to the congressional district impact output.


## [3.3.0] - 2026-03-20

### Added

- Added documentation for economic impact analysis, advanced outputs (DecileImpact, Poverty, Inequality, IntraDecileImpact), regions and scoping strategies, simulation lifecycle (ensure vs run), Dynamic class, data loading, and simulation modifiers. Added US budgetary impact example script. Fixed PR docs CI to use MyST matching production.


## [3.2.4] - 2026-03-17

### Changed

- Skip redundant Lint and Test in Phase 2 of push workflow since code is identical to Phase 1


## [3.2.3] - 2026-03-17

### Fixed

- Use GitHub App token in push workflow Versioning job to enable auto-triggering of Phase 2 (Publish)


## [3.2.2] - 2026-03-17

### Changed

- Consolidate CI/CD workflows into a unified push workflow with two-phase sentinel pattern, enforce changelog fragments on PRs

### Fixed

- Use GITHUB_TOKEN instead of missing POLICYENGINE_GITHUB PAT in push workflow


## [3.2.1] - 2026-03-10

### Changed

- Migrated from changelog_entry.yaml to towncrier fragments to eliminate merge conflicts.
- Switched code formatter from black to ruff format.


# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), 
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.2.0] - 2026-02-24 17:31:22

### Added

- Python 3.14 support

## [3.1.16] - 2026-01-25 14:20:29

### Changed

- Bumped policyengine-core minimum version to 3.23.5 for pandas 3.0 compatibility

## [3.1.15] - 2025-12-14 23:51:27

### Added

- Household impacts

## [3.1.14] - 2025-12-10 21:59:24

### Fixed

- Improvements to loading taxbenefitsystems.

## [3.1.13] - 2025-12-10 19:29:28

### Fixed

- Naming improvements.

## [3.1.12] - 2025-12-10 14:43:52

### Fixed

- Bug where all datasets would be the last year.

## [3.1.11] - 2025-12-02 14:03:39

### Fixed

- Caching didn't save time!

## [3.1.10] - 2025-12-02 13:02:37

### Fixed

- Caching failure.

## [3.1.9] - 2025-12-02 12:48:37

### Fixed

- Added caching of saved simulations

## [3.1.8] - 2025-12-02 00:20:11

### Fixed

- Dataset speedup with better handling of string cols.

## [3.1.7] - 2025-11-24 16:34:53

### Fixed

- Build error

## [3.1.6] - 2025-11-24 16:23:57

### Fixed

- Parameter values now accessible from models.

## [3.1.5] - 2025-11-21 12:59:36

### Fixed

- Minor fixes

## [3.1.4] - 2025-11-20 14:06:49

### Fixed

- Minor fixes

## [3.1.3] - 2025-11-18 13:46:23

### Fixed

- Entity variables moved out to an editable constant.

## [3.1.2] - 2025-11-18 11:09:18

### Fixed

- Standardised saving and loading of simulations.

## [3.1.1] - 2025-11-17 11:45:43

### Added

- Policy and Dynamic classes now support addition operator (__add__) to combine policies and dynamics.
- Parameter values are appended when combining policies/dynamics.
- Simulation modifiers are chained in sequence when combining policies/dynamics.

## [3.1.0] - 2025-11-17 10:25:50

## [3.0.0] - 2025-09-23 08:43:22

### Fixed

- Major version bump to fix pypi issues.

## [2.0.0] - 2025-09-21 22:29:03

### Added

- Consolidated models and database integration.

## [1.0.0] - 2025-09-21 22:26:17

### Added

- Complete rewrite.

## [0.6.1] - 2025-08-14 08:11:19

### Fixed

- Fixed UK dataset loading issue.

## [0.6.0] - 2025-07-17 10:27:55

### Fixed

- Updated the UK data to the latest survey year.

## [0.5.0] - 2025-06-26 20:04:46

### Added

- Unit test for GeneralEconomyTask.calculate_cliffs() and fixture for the test
- Test for calculate_single_economy with cliff impacts

## [0.4.5] - 2025-06-05 05:08:16

### Fixed

- Added more log messages.

## [0.4.4] - 2025-06-04 07:35:40

### Fixed

- ECPS handling issue.

## [0.4.3] - 2025-06-02 07:53:55

### Fixed

- Removed bad type check.

## [0.4.2] - 2025-05-30 21:12:45

### Added

- Tests for Simulation._set_data()

### Changed

- Disambiguated filepath management in Simulation._set_data()
- Refactored Simulation._set_data() to divide functionality into smaller methods
- Prevented passage of non-Path URIs to Dataset.from_file() at end of Simulation._set_data() execution

## [0.4.1] - 2025-05-27 11:10:28

### Fixed

- Model and data versions are always available.

## [0.4.0] - 2025-05-26 21:26:48

### Added

- Error handling for data and package version mismatches.

## [0.3.10] - 2025-05-23 00:09:23

### Fixed

- Always look for new data file versions even if we have a local copy of one.

## [0.3.9] - 2025-05-20 08:28:29

### Fixed

- Added cliff impacts.

## [0.3.8] - 2025-05-19 22:42:39

### Fixed

- google storage caching is now fully sync, not async and reenabled.

## [0.3.7] - 2025-05-19 16:53:05

### Fixed

- revert cached downloads from google storage

## [0.3.6] - 2025-05-16 16:18:15

### Fixed

- Removed max and min year bounds for Simulations.

## [0.3.5] - 2025-05-16 14:00:30

### Fixed

- downloads from google storage should now be properly cached.

## [0.3.4] - 2025-05-16 12:55:50

### Fixed

- Fixed `format_fig` to work with Python 3.11.

## [0.3.3] - 2025-05-16 12:23:45

### Added

- Changelog entry check.

## [0.3.2] - 2025-05-15 21:56:02

### Added

- new class CachingGoogleStorageClient for locally caching gs files to disk.

## [0.3.1] - 2025-05-15 15:52:24

### Changed

- Refactored ParametricReform schema into clearer subschemas.
- Added conversion of Infinity and -Infinity to np.inf and -np.inf.

## [0.3.0] - 2025-05-13 23:23:01

### Changed

- Economy simulation comparisons now include country package version

## [0.2.1] - 2025-04-30 11:33:36

### Added

- Default dataset handling (extra backups added).

### Fixed

- Bug in state tax revenue calculation.

## [0.2.0] - 2025-04-29 13:08:11

### Added

- Google Cloud Storage data downloads.

## [0.1.3] - 2025-04-26 16:25:19

### Fixed

- Gracefully handle HuggingFace 429s.

## [0.1.2] - 2025-04-26 16:21:55

### Fixed

- Gracefully handle data download 429s.

## [0.1.1] - 2025-02-21 14:02:22

### Fixed

- Dependency for `pkg_resources`.

## [0.1.0] - 2024-11-30 00:00:00

### Added

- Initial version of package.



[3.2.0]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.16...3.2.0
[3.1.16]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.15...3.1.16
[3.1.15]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.14...3.1.15
[3.1.14]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.13...3.1.14
[3.1.13]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.12...3.1.13
[3.1.12]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.11...3.1.12
[3.1.11]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.10...3.1.11
[3.1.10]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.9...3.1.10
[3.1.9]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.8...3.1.9
[3.1.8]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.7...3.1.8
[3.1.7]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.6...3.1.7
[3.1.6]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.5...3.1.6
[3.1.5]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.4...3.1.5
[3.1.4]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.3...3.1.4
[3.1.3]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.2...3.1.3
[3.1.2]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.1...3.1.2
[3.1.1]: https://github.com/PolicyEngine/policyengine.py/compare/3.1.0...3.1.1
[3.1.0]: https://github.com/PolicyEngine/policyengine.py/compare/3.0.0...3.1.0
[3.0.0]: https://github.com/PolicyEngine/policyengine.py/compare/2.0.0...3.0.0
[2.0.0]: https://github.com/PolicyEngine/policyengine.py/compare/1.0.0...2.0.0
[1.0.0]: https://github.com/PolicyEngine/policyengine.py/compare/0.6.1...1.0.0
[0.6.1]: https://github.com/PolicyEngine/policyengine.py/compare/0.6.0...0.6.1
[0.6.0]: https://github.com/PolicyEngine/policyengine.py/compare/0.5.0...0.6.0
[0.5.0]: https://github.com/PolicyEngine/policyengine.py/compare/0.4.5...0.5.0
[0.4.5]: https://github.com/PolicyEngine/policyengine.py/compare/0.4.4...0.4.5
[0.4.4]: https://github.com/PolicyEngine/policyengine.py/compare/0.4.3...0.4.4
[0.4.3]: https://github.com/PolicyEngine/policyengine.py/compare/0.4.2...0.4.3
[0.4.2]: https://github.com/PolicyEngine/policyengine.py/compare/0.4.1...0.4.2
[0.4.1]: https://github.com/PolicyEngine/policyengine.py/compare/0.4.0...0.4.1
[0.4.0]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.10...0.4.0
[0.3.10]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.9...0.3.10
[0.3.9]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.8...0.3.9
[0.3.8]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.7...0.3.8
[0.3.7]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.6...0.3.7
[0.3.6]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.5...0.3.6
[0.3.5]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.4...0.3.5
[0.3.4]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.3...0.3.4
[0.3.3]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.2...0.3.3
[0.3.2]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.1...0.3.2
[0.3.1]: https://github.com/PolicyEngine/policyengine.py/compare/0.3.0...0.3.1
[0.3.0]: https://github.com/PolicyEngine/policyengine.py/compare/0.2.1...0.3.0
[0.2.1]: https://github.com/PolicyEngine/policyengine.py/compare/0.2.0...0.2.1
[0.2.0]: https://github.com/PolicyEngine/policyengine.py/compare/0.1.3...0.2.0
[0.1.3]: https://github.com/PolicyEngine/policyengine.py/compare/0.1.2...0.1.3
[0.1.2]: https://github.com/PolicyEngine/policyengine.py/compare/0.1.1...0.1.2
[0.1.1]: https://github.com/PolicyEngine/policyengine.py/compare/0.1.0...0.1.1
