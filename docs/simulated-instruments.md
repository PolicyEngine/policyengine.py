---
title: "Simulated instruments"
---

A simulated eligibility instrument runs one fixed population under the modelled rules for each state. `pe.us.flat_file_microsimulation` keeps the people fixed and changes their assigned state. The results also reflect the model's geographic defaults, including its choice of county for a moved household.

## The recipe

```python
import pandas as pd
import policyengine as pe
from policyengine.countries.us.data import US_STATE_FIPS

people = pd.read_csv("your_survey.csv", dtype={"county_fips": str})

snap_eligible = {}
for state in US_STATE_FIPS:
    sim = pe.us.flat_file_microsimulation(
        people,
        year=2024,
        state=state,
        spm={"geography_kind": "national"},
    )
    snap_eligible[state] = sim.calculate("is_snap_eligible", "2024-01").mean()
```

`US_STATE_FIPS` maps postal codes to FIPS codes for the 50 states and DC, so the loop runs 51 times. `state` takes a postal code or a FIPS code as an integer or numeric string.

`calculate` returns a weighted series, and `mean()` gives a weighted share of the variable's own entity. For `is_snap_eligible` the share is among SPM units, and for `is_medicaid_eligible` it is among people. A monthly variable such as `is_snap_eligible` takes a month, and an annual one such as `state_income_tax` takes a year.

Pass `reform=` to run a reform in every state, and read the baseline arm from `sim.baseline`. The helper applies the reform once. Both arms use the same resolved SPM selection, and the baseline uses the starting policy, including any changes on an explicit `tax_benefit_system`.

Preparation moves employment income, self-employment income, SSTB self-employment income, weekly hours and long-term capital gains into the model's pre-response inputs so both arms start with the same values. Supply either name for each period, or identical values under both names.

To run each household in the state your file records, leave `state` out. The file then needs `state_fips`.

## What your file needs

The file holds one row per person. Name a column after a PolicyEngine variable, or `variable__period` to date it. Undated columns use `year`, and permanent model inputs use `ETERNITY`. Use one calendar year per annual input column and one `variable__YYYY-MM` column per month for monthly inputs such as `snap`. Group membership and roles stay fixed across periods. The loader reads `person_{group}_role` columns and uses a bare `role` column for groups without their own roles. Preparation combines identical dated role columns and refuses unrecognized roles.

| Column | Needed | Notes |
| --- | --- | --- |
| `household_id`, `tax_unit_id`, `spm_unit_id`, `family_id`, `marital_unit_id` | Yes | Put each on every person's row. Use whole-number IDs that identify each group across the file and that the model can store exactly. |
| `age` | Yes | Supply a real age that remains finite in model storage for each person in the requested year or an earlier year. |
| `state_fips` | Unless you pass `state` | Give each household a recorded state for the requested year or an earlier year. If you supply several years, the state and other recorded geography must agree across them. |
| `person_id` | No | Give each person a unique whole-number ID. The helper numbers the rows if you leave it out. |
| `household_weight` | No | Every household weighs 1 without it. Supply it to call `subsample`, which needs input weights. |
| `employment_income` and other inputs | As your measure needs | Give each input in its variable's period. For example, `employment_income` holds annual dollars. Inputs you omit take their defaults, usually zero. |
| `county_fips` | For county-based SPM thresholds | Read it as text to keep leading zeroes. The helper pads a value such as `6037` to `06037` and treats a blank as missing. |

County-based SPM thresholds require a five-digit `county_fips` for each measured household. State assignment clears `county_fips`. Pass `spm={"geography_kind": "national"}` for SPM thresholds and outcomes that depend on them after assignment.

Use `people.groupby(column, sort=False).ngroup() + 1` to renumber IDs that already identify entities across the file. If the survey restarts its group IDs in each household, use `household_id` and the original group ID together.

```python
for column in ["tax_unit_id", "spm_unit_id", "family_id", "marital_unit_id"]:
    people[column] = people.groupby(["household_id", column], sort=False).ngroup() + 1
```

Keep a mapping to the original IDs if you use them to join results. Update any input that references a renumbered ID, such as `medicaid_claiming_tax_unit_id` when you renumber tax units. Give a claimable tax unit a positive ID. Use `0` for a person with no known claiming tax unit. `parent_1_id` and `parent_2_id` hold a parent's `person_id`, with `0` for an unknown parent, so give people nonzero IDs when you link parents. The four `social_security_*_worker_id` inputs hold the worker's `person_id` as text. Leave them blank for no link.

Household subsampling can remove a linked claiming tax unit and change Medicaid household construction. Keep linked households together when those relationships matter to your analysis.

Inspect prepared inputs with `pe.us.prepare_flat_file(people, year=2024, state="MS")`. Preparation uses the base US variable registry unless you pass an explicit `tax_benefit_system` to `pe.us.flat_file_microsimulation`. The helper logs and drops columns for variables absent from that registry, including variables that only `reform=` adds.

`prepare_flat_file` refuses files with these problems.

- Missing required columns or rows.
- Blank, Boolean, text, fractional or unstorable IDs, repeated person IDs, negative Medicaid claimant IDs, or conflicting ID or role columns.
- Groups that span more than one group required to contain them, such as a tax unit split across two SPM units.
- Rows in one group that disagree on a group-level input such as `household_weight`.
- Duplicate inputs for the same variable and model period, conflicting values for a pre-response input pair, or inputs outside their required period.
- Missing or unrecognised Boolean values. Use `True`, `False`, `1` or `0`. For categorical inputs, give a model enum name such as `GROUP_1` or an in-range integer in an integer-typed column. The helper refuses Python enum members.
- County, tract, block or congressional district codes whose state prefix disagrees with the recorded state, or changes between years in recorded location inputs such as county FIPS or ZIP code.
- `state_code`, `state_code_str`, `state_name`, `county` or `county_str` when running with recorded states. Use `state_fips` and `county_fips` for recorded geography.

The helper warns about well-formed `county_fips` codes absent from the model's lookup. When the model cannot resolve a supplied county FIPS or the file omits it, the county formula uses the state's first county by default. `flat_file_microsimulation` keeps inferred counties out of county storage so the model can calculate them for each year.

The helper converts string inputs to text before checking group agreement and loading the file. It pads numeric three-digit and five-digit ZIP codes to their respective widths.

## Reading results back

Each person-level result follows the rows of your file. Group-level results follow the order your file first names each group. Pass `map_to="person"` for one value per row.

```python
people["state_tax"] = sim.calculate("state_income_tax", 2024, map_to="person").values
```

`map_to="person"` repeats a group's value on each member's row, so a sum across rows counts it once per member. `sim.calculate("household_id", 2024)` returns the household IDs you supplied. Each ID column uses its own model storage type. For example, `family_id` uses 32-bit floating-point storage, which can represent every integer through 16,777,216 and only some larger integers. Use the `ngroup()` recipe if your IDs exceed the exact range of their storage type.

Preparation recodes membership aliases such as `person_family_id` to zero-based group positions in order of first appearance. If an alias is the only column identifying a group, its labels must also fit the group ID's storage type.

## What a state change clears

Passing `state` sets `state_fips` in every covered year for every household, including those already in the assigned state. It removes state labels, county, ZIP code, congressional district, tract and other local geography. It also removes residence flags such as `is_rural`, `in_la` and `pa_philadelphia_wage_tax_resident`, and location-based program inputs such as ACA rating areas, SNAP utility regions, child-care eligibility areas based on household residence, HUD rent lookups and `md_applicable_local_tax_rate`.

In either mode, the helper clears and logs supplied state-derived inputs such as `state_group`, the state SNAP utility allowance flag, state school meal and Medicaid classifications, and the SNAP ABAWD state timing flags. State assignment keeps a formula-backed observation when its bundled formula only passes another observation through, or adds or subtracts a fixed list of them, and everything it reads in the end is a pure input. These formulas use no cleared geography, state flag, parameter or eligibility condition. State assignment also keeps the audited provider areas, source IDs and roles. It clears and logs other formula-backed overrides, including calculated outcomes such as `snap` and `eitc`, so the model calculates them under the assigned state's rules. State assignment keeps an audited formula-backed override only when it and its audited inputs match their bundled definitions, including when you supply your own system. It compares each formula's code and the objects that code refers to. It also compares the fields the model reads to load, store and calculate a value: entity key, plural and person flag, period, end date, value type, storage type, stored default, enum, quantity type, period-size independence, required prior computation, input and output handlers, `adds`, `subtracts`, `defined_for`, uprating, declared parameter dependencies and value limits. An enum that the variable's file imports must be the bundled class itself. An enum that the file declares must have the same name, members, order and encoding. The helper does not compare descriptive fields such as labels, units and references. It keeps an audited variable that has no formula in the supplied system, such as Oregon's provider area `or_erdc_provider_area`, without this comparison. The comparison finds definitions that an update or reform has changed; it is not a security boundary against a system built to imitate the bundled one.

After structural reforms, the helper checks both the run and baseline policies. In both recorded and assigned state runs, it refuses a policy that neutralizes or abolishes a variable needed for state resolution or file structure. This includes `state_fips`, supplied recorded locations, entity IDs, memberships and model-backed roles. The same rule applies to pre-response inputs that preparation writes. For assigned states, it refuses a retained formula-backed override when either policy changes, neutralizes or abolishes the override or an input it is built from, changes their uprating, or disables input carry-over. Abolition at any date counts, including dates outside the input years. For an override refused by the assigned-state formula check, omit it, supply its unaffected components, or use recorded states.

When you assign a state, the helper also warns which retained columns come from the model's `gov` modules. These can include take-up flags and the audited child-care provider rate areas. The provider areas describe the provider's location even when the model uses household geography as their default. Pure inputs can stay fixed across runs, including take-up flags and employer-specific rate overrides.

State assignment keeps reported totals for `pension_income`, `interest_income`, `dividend_income` and `retirement_distributions` when your survey omits their components. SNAP reads those totals as unearned income. It also keeps `ordinary_dividend_income` and the taxable and tax-exempt subtotals `taxable_pension_income`, `tax_exempt_pension_income`, `taxable_retirement_distributions` and `tax_exempt_retirement_distributions`.

For Social Security, supply the benefits `social_security_retirement`, `social_security_disability`, `social_security_survivors` and `social_security_dependents`. The model stores each as its reported amount and recalculates the benefit under the active policy, so state assignment keeps them. It ignores a supplied `social_security` total, which would hold fixed a sum the model now recalculates from those benefits.

Other retained observations include `is_tanf_enrolled`, `ne_dhhs_has_special_needs`, `able_contributions`, `public_pension_income`, `care_expenses`, `phone_expense`, `current_pregnancies`, `spm_unit_cash_assets` and `spm_unit_non_premium_medical_out_of_pocket_expenses`. Their bundled formulas use fixed terms that ultimately come from pure inputs. Program calculations that select components through policy parameters recalculate under the active policy.

State assignment keeps supplied person and group weights. Outcomes that read those weights use the supplied values. Medicaid allocation reads `person_weight`, and SPM income deciles read `spm_unit_weight`. Household weights drive weighted household sampling and supply the weights attached to `calculate()` results. When subsampling, Core preserves each supplied weight column's total on its own entity. With `quantize_weights=False`, the selected entities must have a nonzero total for each supplied weight column whose source total is nonzero.

Rules that read the county enum use the state's first county alphabetically when a county is missing. In Minnesota that is Aitkin County. County-based SPM thresholds require a five-digit `county_fips` for each measured household. State assignment clears `county_fips`. Pass `spm={"geography_kind": "national"}` for SPM thresholds and outcomes that depend on them after assignment.

## What to watch for

- **Years after your file.** The model can carry your latest input values forward and uprates inputs with an uprating rule. In this bundle, $20,000 of 2024 earnings reads as $20,987 in 2025, and a 2024 household weight of 1,000 reads as 1,009 in 2025, rounded to the nearest dollar and whole weight.
- **Years before your inputs.** Calculate outcomes for years the file describes. When a simulation reads a year before the relevant inputs, values can fall back to model defaults, including California and age 40.
- **Medicaid dollars.** The Medicaid cost model divides each state’s spending using enrollment weights and cost indices in the file. A reformed run uses the baseline arm’s allocation denominator. A small sample can therefore produce very large amounts per person. `healthcare_benefit_value` includes those Medicaid amounts. Use `is_medicaid_eligible` to measure eligibility.
- **Deciles.** SPM income deciles rank SPM units within your file.
- **Rebuilding a file from export.** Keep columns with the `__ETERNITY` suffix when you filter `sim.to_input_dataframe()` to one year. When rebuilding from the default export, retain source-supplied formula-backed overrides, including supplied `person_id` and `snap`, and structural role columns.
- **Minors on their own.** The SPM calculation needs someone aged 18 or over in each SPM unit, or someone aged 15 to 17 with `is_household_head`, `is_household_spouse` or `is_spm_independent_minor_role` set. These inputs use `__ETERNITY`. If your file supplies `is_spm_independent_minor_role`, copy it from your source to the new flat file as `is_spm_independent_minor_role__ETERNITY`.
- **Changing state after the build.** Build a fresh simulation with `state=` to compare another state. On the root simulation, `sim.set_input("state_fips", ...)` can leave stored geography and previously calculated dependent values in place.
