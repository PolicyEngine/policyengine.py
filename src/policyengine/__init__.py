"""PolicyEngine — one Python API for tax and benefit policy.

Canonical entry points for a fresh coding session:

.. code-block:: python

    import policyengine as pe

    # Single-household calculator (US).
    result = pe.us.calculate_household(
        people=[{"age": 35, "employment_income": 60000}],
        tax_unit={"filing_status": "SINGLE"},
        household={"state_code": "NY", "county_fips": "36061"},
        year=2026,
        reform={"gov.irs.credits.ctc.amount.adult_dependent": 1000},
    )
    print(result.tax_unit.income_tax, result.household.household_net_income)

    # UK:
    uk_result = pe.uk.calculate_household(
        people=[{"age": 30, "employment_income": 50000}],
        year=2026,
    )

    # Lower-level microsimulation building blocks.
    from policyengine import Simulation  # or: pe.Simulation

Each country module exposes ``calculate_household``, ``model``
(the pinned ``TaxBenefitModelVersion``), and the microsim helpers.
"""

import os
from importlib import import_module, metadata
from importlib.util import find_spec
from typing import TYPE_CHECKING

from policyengine import outputs as outputs
from policyengine.core import Simulation as Simulation

if TYPE_CHECKING:
    from policyengine.geography import (
        GeographyConflictError as GeographyConflictError,
    )
    from policyengine.geography import (
        ResolvedGeography as ResolvedGeography,
    )
    from policyengine.geography import (
        resolve_geography as resolve_geography,
    )
    from policyengine.geography import (
        resolve_household_geography as resolve_household_geography,
    )
    from policyengine.tax_benefit_models import uk as uk
    from policyengine.tax_benefit_models import us as us

_SKIP_COUNTRY_IMPORTS = os.environ.get("POLICYENGINE_SKIP_COUNTRY_IMPORTS") == "1"

# Geography resolution needs microcosm-geo, which the country extras install.
# These names load on first access, so ``import policyengine`` works without it.
_GEOGRAPHY_EXPORTS = frozenset(
    {
        "GeographyConflictError",
        "ResolvedGeography",
        "resolve_geography",
        "resolve_household_geography",
    }
)

try:
    __version__ = metadata.version("policyengine")
except metadata.PackageNotFoundError:
    __version__ = "0+unknown"

__all__ = [
    "GeographyConflictError",
    "ResolvedGeography",
    "Simulation",
    "outputs",
    "resolve_geography",
    "resolve_household_geography",
    "uk",
    "us",
]


def __getattr__(name: str):
    """Load geography or initialise a country when the caller first uses it."""
    if name in _GEOGRAPHY_EXPORTS:
        geography = import_module("policyengine.geography")
        value = getattr(geography, name)
        globals()[name] = value
        return value
    if name not in ("uk", "us"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    country = None
    if not _SKIP_COUNTRY_IMPORTS and find_spec(f"policyengine_{name}") is not None:
        country = import_module(f"policyengine.tax_benefit_models.{name}")
    globals()[name] = country
    return country


def __dir__() -> list[str]:
    return sorted(globals().keys() | set(__all__))


# The wrapper's own version as imported, for receipts to compare with what is
# installed when they are built.
from policyengine.provenance.loaded import (  # noqa: E402
    record_loaded_versions as _record_loaded_versions,
)

_record_loaded_versions(("policyengine",))
