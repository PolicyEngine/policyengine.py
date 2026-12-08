# UK Budget reform contract rows

`evaluate_case_rows.json` holds report rows of the UK Budget reform contract
runner (`policyengine.tax_benefit_models.uk.budget_reform_contract`) over
fixed fake routes. `tests/test_uk_budget_reform_contract.py` compares the
runner's rows with it; `tests/uk_contract_row_scenarios.py` says how the rows
were recorded and how to record them again.

The real contract reports once kept here (`pinned_uk_2.125.1_defects.json`,
`full_released_uk_2.135.0.json` and `population_pass_max_examples_0.json`)
were removed with the UK qualification pipeline, whose tests were the only
ones that read them. A full report's population rows are computed on the
survey dataset: check any new report fixture for counts from 1 to 9 before
committing it.
