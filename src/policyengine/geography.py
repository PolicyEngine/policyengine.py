"""Engine-agnostic geography resolution at the ``policyengine.py`` boundary.

Delegates to ``microcosm-geo`` (pure NumPy, zero dependency on
``policyengine-core`` or Axiom) so coarse user inputs (e.g. ``zip_code``,
``state_code``, ``county``, ``in_nyc``, ``local_authority``) are validated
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


def geography_provenance_dict(
    resolved: ResolvedGeography | None,
    *,
    applied_to_engine: bool = True,
) -> dict[str, Any] | None:
    """Format a :class:`ResolvedGeography` for ``HouseholdResult.provenance``.

    ``applied_to_engine`` records whether the downstream rules engine consumed
    the canonical anchor (``mode="anchor"`` / ``"passthrough"``) or ran on
    pre-spine legacy inputs with ``microcosm-geo`` acting only as validator
    (``mode="validation_only"``).
    """
    if resolved is None:
        return None
    if not applied_to_engine:
        mode = "validation_only"
    elif resolved.is_passthrough:
        mode = "passthrough"
    else:
        mode = "anchor"
    return {
        **resolved.attributes,
        "applied_to_engine": applied_to_engine,
        "mode": mode,
        "supplied_fields": list(resolved.supplied_fields),
        "inferred_fields": list(resolved.inferred_fields),
        "spine_sha256": resolved.spine_sha256,
        "vintages": dict(resolved.vintages),
        "aliases_applied": dict(resolved.aliases_applied),
    }


def resolve_household_geography(
    country: str,
    household: Mapping[str, Any],
    *,
    axis_variables: frozenset[str] = frozenset(),
    model_supports_anchor: bool = True,
) -> tuple[dict[str, Any], ResolvedGeography | None]:
    """Resolve geographic keys in a single household input dict via ``microcosm-geo``.

    Returns ``(normalized_household, resolved)`` where ``normalized_household``
    replaces redundant coarse geographic aliases with the canonical anchor
    (``block_geoid`` for US, ``oa_code`` for UK) when ``model_supports_anchor``
    is True, while keeping all non-geography household fields intact. When
    ``model_supports_anchor`` is False (pre-spine country models), validates
    constraints and returns full provenance while preserving the caller's
    legacy inputs unchanged. When ``axis_variables`` varies a geographic
    variable, skips fixed anchor injection and returns ``(dict(household), None)``
    so each axis point retains its own geography.

    Raises :class:`GeographyConflictError` on empty intersections or unknown
    geographic codes.
    """
    resolver = get_resolver(country)
    if axis_variables & resolver.constraint_variables:
        return dict(household), None

    geo_keys = [
        k
        for k in household
        if k in resolver.constraint_variables and k not in axis_variables
    ]
    constraints = {k: household[k] for k in geo_keys}
    resolved = resolver.resolve(constraints)

    out = dict(household)
    if resolved.is_passthrough or not model_supports_anchor:
        # Preserve passthrough territory fields or pre-spine model inputs.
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
    "geography_provenance_dict",
    "lookup",
    "resolve_geography",
    "resolve_household_geography",
]
