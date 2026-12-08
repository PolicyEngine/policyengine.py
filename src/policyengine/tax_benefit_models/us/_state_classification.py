"""Bundled overrides with meanings independent of assigned household state."""

# These inputs identify where care is provided. The model may use residence
# to calculate a default when the provider location is missing.
STATE_ASSIGNMENT_PROVIDER_INPUTS = {
    "il_ccap_county_group": "Illinois CCAP rate group of the provider's county.",
    "ks_ccap_rate_group": "Kansas CCAP rate group of the care provider.",
    "or_erdc_provider_area": "Oregon ERDC rate area of the care provider.",
    "sd_cca_region": "South Dakota CCA rate region of the care provider.",
    "wa_wccc_center_region": "Washington WCCC rate region of the care center.",
}

# Fixed sums of observations used by the guide's SNAP, Medicaid, tax and SPM
# outcomes. Some terms are themselves audited sums of pure inputs. A program
# total whose components are selected by policy parameters is a calculation.
STATE_ASSIGNMENT_OBSERVED_ADDS = {
    "capital_gains_28_percent_rate_gain": (
        "Tax unit gains from collectibles and small business stock.",
        (
            "long_term_capital_gains_on_collectibles",
            "long_term_capital_gains_on_small_business_stock",
        ),
    ),
    "current_pregnancies": (
        "Reported number of expected children for Medicaid.",
        ("is_pregnant",),
    ),
    "dividend_income": (
        "Reported dividends under the legacy name read by SNAP.",
        ("ordinary_dividend_income",),
    ),
    "interest_income": (
        "Reported interest across taxable and tax-exempt accounts.",
        ("tax_exempt_interest_income", "taxable_interest_income"),
    ),
    "investment_in_529_plan": (
        "Reported 529 contributions for the tax unit.",
        ("investment_in_529_plan_indv",),
    ),
    "non_mortgage_interest": (
        "Reported investment interest expense.",
        ("investment_interest_expense",),
    ),
    "ordinary_dividend_income": (
        "Reported sum of qualified and non-qualified dividends.",
        ("qualified_dividend_income", "non_qualified_dividend_income"),
    ),
    "partnership_s_corp_income": (
        "Reported combined partnership and S-corporation income.",
        ("partnership_income", "s_corp_income"),
    ),
    "pension_income": (
        "Reported pension income across taxable and tax-exempt sources.",
        ("tax_exempt_pension_income", "taxable_pension_income"),
    ),
    "phone_expense": (
        "Reported phone cost under the name used for SNAP utilities.",
        ("phone_cost",),
    ),
    "retirement_distributions": (
        "Reported distributions across taxable and tax-exempt retirement accounts.",
        ("taxable_retirement_distributions", "tax_exempt_retirement_distributions"),
    ),
    "social_security": (
        "Reported Social Security benefits across the four benefit categories.",
        (
            "social_security_dependents",
            "social_security_disability",
            "social_security_retirement",
            "social_security_survivors",
        ),
    ),
    "spm_unit_cash_assets": (
        "Reported bank, stock and bond assets for the SPM unit.",
        ("bank_account_assets", "stock_assets", "bond_assets"),
    ),
    "spm_unit_non_premium_medical_out_of_pocket_expenses": (
        "Reported non-premium medical spending for the SPM unit.",
        ("other_medical_expenses", "over_the_counter_health_expenses"),
    ),
    "tax_exempt_pension_income": (
        "Reported tax-exempt private and public pension income.",
        ("tax_exempt_public_pension_income", "tax_exempt_private_pension_income"),
    ),
    "tax_exempt_retirement_distributions": (
        "Reported tax-exempt distributions across retirement plans.",
        (
            "tax_exempt_ira_distributions",
            "tax_exempt_401k_distributions",
            "tax_exempt_sep_distributions",
            "tax_exempt_403b_distributions",
        ),
    ),
    "tax_unit_social_security": (
        "Reported Social Security benefits for the tax unit.",
        ("social_security",),
    ),
    "tax_unit_unemployment_compensation": (
        "Reported unemployment compensation for the tax unit.",
        ("unemployment_compensation",),
    ),
    "taxable_pension_income": (
        "Reported taxable private and public pension income.",
        ("taxable_public_pension_income", "taxable_private_pension_income"),
    ),
    "taxable_retirement_distributions": (
        "Reported taxable distributions across retirement plans.",
        (
            "taxable_ira_distributions",
            "taxable_401k_distributions",
            "taxable_sep_distributions",
            "taxable_403b_distributions",
            "keogh_distributions",
        ),
    ),
    "us_govt_interest": (
        "Reported interest on U.S. government obligations for the tax unit.",
        ("us_govt_interest_person",),
    ),
}

# Pure inputs, including stored take-up flags and draws, are handled by the
# same policy regardless of name. These are the additional audited overrides.
STATE_ASSIGNMENT_OVERRIDES = {
    **STATE_ASSIGNMENT_PROVIDER_INPUTS,
    **{name: reason for name, (reason, _) in STATE_ASSIGNMENT_OBSERVED_ADDS.items()},
    "care_expenses": "Reported adult dependent or spousal care costs before subsidies.",
    "is_spm_independent_minor_role": "Recorded household role for SPM measurement.",
    "person_id": "Identity of the person in the source file.",
    "tax_unit_household_id": "ID of the household containing the tax unit.",
}

# Non-provider defaults read pure inputs, sometimes through another audited
# sum. Check these dependencies in the starting and effective registries.
STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES = {
    **{
        name: frozenset(terms)
        for name, (_, terms) in STATE_ASSIGNMENT_OBSERVED_ADDS.items()
    },
    "care_expenses": frozenset({"pre_subsidy_care_expenses"}),
    "is_spm_independent_minor_role": frozenset(
        {"is_household_head", "is_household_spouse"}
    ),
    "person_id": frozenset({"age"}),
    "tax_unit_household_id": frozenset({"household_id"}),
}
