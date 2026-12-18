---
title: "Impact analysis"
---

`economic_impact_analysis` runs a baseline and a reform simulation through a bundled set of outputs — decile impacts, program statistics, poverty, and inequality — and returns a typed `PolicyReformAnalysis`. UK analysis also includes wealth-decile impact outputs.

## Usage

```python
import policyengine as pe
from policyengine.core import Simulation

datasets = pe.us.ensure_datasets(years=[2026])
dataset = next(iter(datasets.values()))

baseline = Simulation(dataset=dataset, tax_benefit_model_version=pe.us.model)
reformed = Simulation(
    dataset=dataset,
    tax_benefit_model_version=pe.us.model,
    policy={"gov.irs.credits.ctc.amount.base[0].amount": 3_000},
)

analysis = pe.us.economic_impact_analysis(baseline, reformed)
```

The UK equivalent is `pe.uk.economic_impact_analysis`. Both call `Simulation.ensure()` internally — run/cached simulations are reused, fresh ones are computed and cached.

## What it returns

A `PolicyReformAnalysis` with:

| Attribute | Type | Content |
|---|---|---|
| `decile_impacts` | `OutputCollection[DecileImpact]` | Household-weighted net income means, changes, and outcome counts within person-weighted income deciles; negative-income rows are excluded from reported deciles |
| `wealth_decile_impacts` | `OutputCollection[DecileImpact]` | UK only: household net income impacts grouped by `household_wealth_decile` |
| `intra_wealth_decile_impacts` | `OutputCollection[IntraDecileImpact]` | UK only: within-wealth-decile distribution of household net income changes |
| `program_statistics` | `OutputCollection[ProgramStatistics]` | Totals, counts, winners/losers per program |
| `budgetary_impact` | `BudgetaryImpact` | US only: the reform's budgetary impact as `federal`, `state`, `unattributed` and their `total`, positive when the government is better off. It counts the changes in household taxes and benefits, in the government's cost of Medicaid, CHIP and the Medicare Savings Programs, and in federal employer payroll tax (Social Security, Medicare and federal unemployment tax), which `household_tax` leaves out; `federal` counts that employer tax too. Releases of policyengine-us that pass a change in federal employer payroll tax on to wages also change the household taxes and benefits that depend on wages, such as income tax, employee payroll tax and refundable credits, and the figure nets those changes against the employer tax change. State and local employer payroll taxes, which change with the new wages where they apply to them, are not counted |
| `baseline_poverty` | `OutputCollection[Poverty]` | Baseline rates by measure and demographic group |
| `reform_poverty` | `OutputCollection[Poverty]` | Reform rates, same schema as baseline |
| `baseline_inequality` | `Inequality` | Gini plus top / bottom income shares (baseline) |
| `reform_inequality` | `Inequality` | Same, under the reform |

`OutputCollection` exposes `.outputs` (typed list) and `.dataframe` (flat DataFrame).

```python
for prog in analysis.program_statistics.outputs:
    print(prog.program_name, prog.change)

for d in analysis.decile_impacts.outputs:
    print(d.decile, d.absolute_change, d.relative_change)

if hasattr(analysis, "wealth_decile_impacts"):
    for d in analysis.wealth_decile_impacts.outputs:
        print(d.decile, d.absolute_change, d.relative_change)

analysis.reform_inequality.gini - analysis.baseline_inequality.gini
```

For a UK reform's budgetary impact, call `pe.uk.calculate_budgetary_impact`. It returns the changes in the government's tax revenue (`gov_tax`, employer National Insurance included) and spending (the household benefits, the Lifetime ISA bonus and any public spending a reform sets), and their difference, `total`, positive when the government is better off. Not all of that is in the default UK output, so configure the simulations before they run:

```python
pe.uk.configure_budgetary_impact_variables(baseline, reformed)
budget = pe.uk.calculate_budgetary_impact(baseline, reformed)
budget.total
```

## When to call it

- Producing a reform brief covering multiple metrics
- Standardising reporting across reforms where each run should cover the same bundle

## When not to

- If you only need one number (a budget cost, a single poverty rate), `ChangeAggregate` / `Aggregate` / `Poverty` avoids running ~30+ aggregations.
- If you're sweeping a parameter, cache the baseline and build a new reform simulation per iteration:

```python
baseline = Simulation(dataset=dataset, tax_benefit_model_version=pe.us.model)
for amount in [0, 1_000, 2_000, 3_000]:
    reformed = Simulation(
        dataset=dataset,
        tax_benefit_model_version=pe.us.model,
        policy={"gov.irs.credits.ctc.amount.base[0].amount": amount},
    )
    analysis = pe.us.economic_impact_analysis(baseline, reformed)
```

## Composing manually

`economic_impact_analysis` is a thin wrapper over the convenience functions in `policyengine.outputs`. Replicate it if you need a different bundle or can skip sections:

```python
from policyengine.outputs import (
    ChangeAggregate,
    ChangeAggregateType,
    calculate_decile_impacts,
    calculate_us_poverty_rates,
    calculate_us_inequality,
)

budget = ChangeAggregate(
    baseline_simulation=baseline,
    reform_simulation=reformed,
    variable="household_net_income",
    aggregate_type=ChangeAggregateType.SUM,
)
budget.run()

deciles = calculate_decile_impacts(
    baseline_simulation=baseline, reform_simulation=reformed
)

baseline_poverty = calculate_us_poverty_rates(simulation=baseline)
reform_poverty = calculate_us_poverty_rates(simulation=reformed)

baseline_ineq = calculate_us_inequality(simulation=baseline)
reform_ineq = calculate_us_inequality(simulation=reformed)
```

## Next

- [Outputs](outputs.md) — individual output classes and their options
- [Regions](regions.md) — state, constituency, and district breakdowns
- [Examples](examples.md) — runnable scripts using this helper
