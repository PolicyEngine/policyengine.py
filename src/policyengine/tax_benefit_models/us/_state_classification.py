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

# All bundled fixed observations, with their direct inputs. The classification
# test enumerates the entire pinned registry: a pass-through or fixed sum or
# difference qualifies when every terminal component is a pure input and
# neither the definition nor its dependencies read state, policy parameters,
# defined_for guards, or cleared geography. Keep the reviewed inventory here
# rather than authorizing newly registered formulas at runtime.
STATE_ASSIGNMENT_FIXED_OBSERVATIONS = {
    "able_contributions": ("able_contributions_person",),
    "capital_gain_distributions": (
        "schedule_d_capital_gain_distributions",
        "non_sch_d_capital_gains",
    ),
    "capital_gains_28_percent_rate_gain": (
        "long_term_capital_gains_on_collectibles",
        "long_term_capital_gains_on_small_business_stock",
    ),
    "care_expenses": ("pre_subsidy_care_expenses",),
    "current_pregnancies": ("is_pregnant",),
    "dividend_income": ("ordinary_dividend_income",),
    "has_marketplace_health_coverage": (
        "has_marketplace_health_coverage_at_interview",
    ),
    "interest_income": ("tax_exempt_interest_income", "taxable_interest_income"),
    "investment_in_529_plan": ("investment_in_529_plan_indv",),
    "is_tanf_enrolled": ("receives_tanf",),
    "marital_unit_weight": ("household_weight",),
    "ne_dhhs_has_special_needs": ("is_disabled",),
    "nipa_proprietors_income": (
        "self_employment_income_before_lsr",
        "farm_income",
        "partnership_s_corp_income",
    ),
    "non_mortgage_interest": ("investment_interest_expense",),
    "ordinary_dividend_income": (
        "qualified_dividend_income",
        "non_qualified_dividend_income",
    ),
    "partnership_s_corp_income": ("partnership_income", "s_corp_income"),
    "pension_income": ("tax_exempt_pension_income", "taxable_pension_income"),
    "person_weight": ("household_weight",),
    "phone_expense": ("phone_cost",),
    "private_pension_income": (
        "tax_exempt_private_pension_income",
        "taxable_private_pension_income",
    ),
    "public_pension_income": (
        "tax_exempt_public_pension_income",
        "taxable_public_pension_income",
    ),
    "receives_medicaid_long_term_care_services": ("is_in_medicaid_facility",),
    "retirement_distributions": (
        "taxable_retirement_distributions",
        "tax_exempt_retirement_distributions",
    ),
    "sep_distributions": ("taxable_sep_distributions", "tax_exempt_sep_distributions"),
    "social_security": (
        "social_security_dependents",
        "social_security_disability",
        "social_security_retirement",
        "social_security_survivors",
    ),
    "spm_unit_cash_assets": ("bank_account_assets", "stock_assets", "bond_assets"),
    "spm_unit_non_premium_medical_out_of_pocket_expenses": (
        "other_medical_expenses",
        "over_the_counter_health_expenses",
    ),
    "spm_unit_weight": ("household_weight",),
    "ss_claiming_age": ("age",),
    "tax_exempt_pension_income": (
        "tax_exempt_public_pension_income",
        "tax_exempt_private_pension_income",
    ),
    "tax_exempt_retirement_distributions": (
        "tax_exempt_ira_distributions",
        "tax_exempt_401k_distributions",
        "tax_exempt_sep_distributions",
        "tax_exempt_403b_distributions",
    ),
    "tax_unit_grandparents": ("is_grandparent_of_filer_or_spouse",),
    "tax_unit_parents": ("is_parent_of_filer_or_spouse",),
    "tax_unit_partnership_s_corp_income": ("partnership_s_corp_income",),
    "tax_unit_rental_income": ("rental_income",),
    "tax_unit_social_security": ("social_security",),
    "tax_unit_unemployment_compensation": ("unemployment_compensation",),
    "tax_unit_weight": ("household_weight",),
    "taxable_pension_income": (
        "taxable_public_pension_income",
        "taxable_private_pension_income",
    ),
    "taxable_retirement_distributions": (
        "taxable_ira_distributions",
        "taxable_401k_distributions",
        "taxable_sep_distributions",
        "taxable_403b_distributions",
        "keogh_distributions",
    ),
    "taxsim_dividends": ("dividend_income",),
    "taxsim_gssi": ("social_security",),
    "taxsim_intrec": ("taxable_interest_income",),
    "taxsim_pensions": ("pension_income",),
    "taxsim_scorp": ("partnership_s_corp_income",),
    "taxsim_stcg": ("short_term_capital_gains",),
    "taxsim_taxsimid": ("tax_unit_id",),
    "us_govt_interest": ("us_govt_interest_person",),
}

# Structural inputs have their own audit, independent of the observation rule.
STATE_ASSIGNMENT_STRUCTURAL_OVERRIDES = {
    "is_spm_independent_minor_role": "Recorded household role for SPM measurement.",
    "person_id": "Identity of the person in the source file.",
    "tax_unit_household_id": "ID of the household containing the tax unit.",
}
STATE_ASSIGNMENT_STRUCTURAL_DEPENDENCIES = {
    "is_spm_independent_minor_role": frozenset(
        {"is_household_head", "is_household_spouse"}
    ),
    "person_id": frozenset({"age"}),
    "tax_unit_household_id": frozenset({"household_id"}),
}

STATE_ASSIGNMENT_OVERRIDES = {
    **STATE_ASSIGNMENT_PROVIDER_INPUTS,
    **{name: "Fixed observation." for name in STATE_ASSIGNMENT_FIXED_OBSERVATIONS},
    **STATE_ASSIGNMENT_STRUCTURAL_OVERRIDES,
}

# Check these dependencies in the starting and effective registries.
STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES = {
    **{
        name: frozenset(terms)
        for name, terms in STATE_ASSIGNMENT_FIXED_OBSERVATIONS.items()
    },
    **STATE_ASSIGNMENT_STRUCTURAL_DEPENDENCIES,
}
