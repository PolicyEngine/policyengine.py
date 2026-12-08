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

# Pure inputs, including stored take-up flags and draws, are handled by the
# same policy regardless of name. These are the additional audited overrides.
STATE_ASSIGNMENT_OVERRIDES = {
    **STATE_ASSIGNMENT_PROVIDER_INPUTS,
    "is_spm_independent_minor_role": "Recorded household role for SPM measurement.",
    "person_id": "Identity of the person in the source file.",
    "tax_unit_household_id": "ID of the household containing the tax unit.",
}

# The non-provider defaults read only these pure inputs. A custom registry
# can replace one of them, so verify their classification before retaining
# the corresponding override.
STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES = {
    "is_spm_independent_minor_role": frozenset(
        {"is_household_head", "is_household_spouse"}
    ),
    "person_id": frozenset({"age"}),
    "tax_unit_household_id": frozenset({"household_id"}),
}
