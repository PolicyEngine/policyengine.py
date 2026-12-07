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
)


def resolve_geography(
    country: str, constraints: Mapping[str, Any]
) -> ResolvedGeography:
    """Resolve coarse or exact geographic constraints for ``country`` ('us'/'uk')."""
    return _get_country_resolver(country).resolve(constraints)


def geography_provenance_dict(
    resolved: ResolvedGeography | None,
    *,
    applied_to_engine: bool = True,
    year: int | None = None,
) -> dict[str, Any] | None:
    """Format a :class:`ResolvedGeography` for ``HouseholdResult.provenance``.

    ``applied_to_engine`` records whether the downstream rules engine consumed
    the canonical anchor (``mode="anchor"`` / ``"passthrough"``) or ran on
    pre-spine legacy inputs with ``microcosm-geo`` acting only as validator
    (``mode="validation_only"``). When ``year`` is supplied for UK geography,
    pre-reorganization authorities (e.g. Corby before 2021, Carlisle before
    2023) are reflected in ``local_authority`` and ``local_authority_code`` so
    historical receipts agree with the engine.
    """
    if resolved is None:
        return None
    if not applied_to_engine:
        mode = "validation_only"
    elif resolved.is_passthrough:
        mode = "passthrough"
    else:
        mode = "anchor"
    attrs = dict(resolved.attributes)
    if resolved.country == "uk" and year is not None and resolved.anchor:
        from microcosm.geo.countries.uk import (
            UK_LEGACY_LOCAL_AUTHORITY_ABOLITION_YEAR,
        )

        uk_attrs = lookup("uk", [resolved.anchor])
        if uk_attrs.matched.any() and uk_attrs.legacy_local_authority is not None:
            leg_nm = str(uk_attrs.legacy_local_authority[0])
            leg_cd = (
                str(uk_attrs.legacy_local_authority_code[0])
                if uk_attrs.legacy_local_authority_code is not None
                else ""
            )
            if leg_nm and year < UK_LEGACY_LOCAL_AUTHORITY_ABOLITION_YEAR.get(
                leg_nm, 2023
            ):
                attrs["local_authority"] = leg_nm
                if leg_cd:
                    attrs["local_authority_code"] = leg_cd
    return {
        **attrs,
        "applied_to_engine": applied_to_engine,
        "mode": mode,
        "supplied_fields": list(resolved.supplied_fields),
        "inferred_fields": list(resolved.inferred_fields),
        "spine_sha256": resolved.spine_sha256,
        "vintages": dict(resolved.vintages),
        "aliases_applied": dict(resolved.aliases_applied),
    }


def _get_country_resolver(country: str):
    """Return the microcosm-geo resolver, delegating US ``county`` enum decoding
    to ``policyengine_us`` when installed so integer enum indices (e.g.
    ``county=1001`` -> Breathitt County, KY) match native ``policyengine-us``.
    """
    if country.lower() == "us":
        try:
            from policyengine_us.tools.geography.block_resolver import _us_resolver

            return _us_resolver()
        except ImportError:
            pass
        try:
            from microcosm.geo.countries.us import USGeographyResolver
            from policyengine_us.variables.household.demographic.geographic.county.county import (
                County,
            )

            _base_us_resolver = USGeographyResolver()

            def _legacy_pe_county(var_name: str, raw: Any) -> str | None:
                if raw is None:
                    return None
                if isinstance(raw, int) and not isinstance(raw, bool):
                    if raw == 0:
                        return None
                    if 0 < raw < len(County._member_names_):
                        member_name = County._member_names_[raw]
                        if member_name == "UNKNOWN":
                            return None
                        return _base_us_resolver.resolve(
                            {"county": member_name}
                        ).attributes["county_fips"]
                    raise GeographyConflictError(f"Unknown {var_name}={raw!r}.")
                if hasattr(raw, "name"):
                    raw = raw.name
                text = (
                    raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                ).strip()
                if not text or text.upper() == "UNKNOWN":
                    return None
                return _base_us_resolver.resolve({var_name: text}).attributes[
                    "county_fips"
                ]

            return USGeographyResolver(county_resolver=_legacy_pe_county)
        except ImportError:
            pass
    return get_resolver(country)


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
    resolver = _get_country_resolver(country)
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

    preserve_non_text_county_fips = (
        country == "us"
        and "county_fips" in household
        and household["county_fips"] is not None
        and not isinstance(household["county_fips"], (str, bytes))
    )
    preserve_uk_split_brma = False
    if country == "uk" and "brma" in geo_keys:
        primary_brma = str(lookup("uk", [resolved.anchor]).brma[0])
        chosen_brma = resolved.attributes.get("brma")
        if chosen_brma and chosen_brma != primary_brma:
            preserve_uk_split_brma = True
            out["brma"] = str(chosen_brma)
    out[resolved.anchor_name] = resolved.anchor
    for key in geo_keys:
        if key == resolved.anchor_name:
            continue
        if key == "county_fips" and preserve_non_text_county_fips:
            continue
        if key == "brma" and preserve_uk_split_brma:
            continue
        if key in resolver.derived_variables:
            out.pop(key, None)
    return out, resolved


def convert_household_output_value(value: Any) -> Any:
    """Convert a household simulation output value without coercing string IDs to floats."""
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, str):
        return value
    try:
        return float(value)
    except (ValueError, TypeError):
        return str(value) if value is not None else None


__all__ = [
    "GeographyConflictError",
    "ResolvedGeography",
    "convert_household_output_value",
    "geography_provenance_dict",
    "lookup",
    "resolve_geography",
    "resolve_household_geography",
]
