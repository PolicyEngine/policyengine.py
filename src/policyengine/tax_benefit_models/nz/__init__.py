"""New Zealand pilot: Axiom rules engine over Microcosm entity tables.

New Zealand runs on the Axiom rules engine: statutes encoded as RuleSpec YAML
(``TheAxiomFoundation/rulespec-nz``), compiled and executed by
``axiom-rules-engine``, and driven over Microcosm-NZ entity tables
(``person``, ``family``, ``household``) with explicit New Zealand tax-year
bounds (1 April to 31 March).
"""

from .datasets import MicrocosmNewZealandDataset, NZYearData
from .model import (
    ACC_EARNERS_LEVY_EXCLUDING_GST,
    ACC_EARNERS_LEVY_INCLUDING_GST,
    DEFAULT_NZ_MODULES,
    INCOME_TAX_BEFORE_CREDITS,
    NZ_MODULE_BINDINGS,
    AxiomNewZealand,
    AxiomNewZealandPilot,
    NZModuleBinding,
    nz_model,
    nz_tax_year_bounds,
)

__all__ = [
    "ACC_EARNERS_LEVY_EXCLUDING_GST",
    "ACC_EARNERS_LEVY_INCLUDING_GST",
    "AxiomNewZealand",
    "AxiomNewZealandPilot",
    "DEFAULT_NZ_MODULES",
    "INCOME_TAX_BEFORE_CREDITS",
    "MicrocosmNewZealandDataset",
    "NZModuleBinding",
    "NZYearData",
    "NZ_MODULE_BINDINGS",
    "nz_model",
    "nz_tax_year_bounds",
]
