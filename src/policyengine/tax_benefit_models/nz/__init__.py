"""Run rulespec-nz modules on Microcosm-NZ inputs with the Axiom engine.

The pilot reads person, family and household tables from a Microcosm HDF5
artifact. Runs return weighted in-memory tables for the requested New Zealand
tax year, from 1 April through 31 March.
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
