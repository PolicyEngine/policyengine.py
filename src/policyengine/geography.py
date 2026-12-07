"""Engine-agnostic geography resolution at the ``policyengine.py`` boundary.

Delegates to ``microcosm-geo`` (pure NumPy, zero dependency on
``policyengine-core`` or Axiom) so coarse user inputs (e.g. ``zip_code``,
``state_code``, ``postcode``, ``in_nyc``, ``local_authority``) are validated
and resolved once at the orchestration boundary before calling any rules
engine (``policyengine-us``, ``policyengine-uk``, or Axiom).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from microcosm.geo import (
    GeographyConflictError,
    ResolvedGeography,
    get_resolver,
    lookup,
    resolve,
)


def resolve_geography(
    country: str, constraints: Mapping[str, Any]
) -> ResolvedGeography:
    """Resolve coarse or exact geographic constraints for ``country`` ('us'/'uk')."""
    return resolve(country, constraints)


def resolve_household_geography(
    country: str,
    household: Mapping[str, Any],
    *,
    axis_variables: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], ResolvedGeography]:
    """Resolve geographic keys in a single household input dict via ``microcosm-geo``.

    Returns ``(normalized_household, resolved)`` where ``normalized_household``
    replaces redundant coarse geographic aliases with the canonical anchor
    (``block_geoid`` for US, ``oa_code`` for UK) while keeping all non-geography
    household fields intact. Raises :class:`GeographyConflictError` on empty
    intersections or unknown geographic codes.
    """
    resolver = get_resolver(country)
    geo_keys = [
        k
        for k in household
        if k in resolver.constraint_variables and k not in axis_variables
    ]
    constraints = {k: household[k] for k in geo_keys}
    resolved = resolver.resolve(constraints)

    out = dict(household)
    if resolved.is_passthrough:
        # Preserve passthrough territory fields (e.g. US outlying territories).
        return out, resolved

    out[resolved.anchor_name] = resolved.anchor
    for key in geo_keys:
        if key == resolved.anchor_name:
            continue
        if key in resolver.derived_variables:
            out.pop(key, None)
    return out, resolved


__all__ = [
    "GeographyConflictError",
    "ResolvedGeography",
    "lookup",
    "resolve_geography",
    "resolve_household_geography",
]
