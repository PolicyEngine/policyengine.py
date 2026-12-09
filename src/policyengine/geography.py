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


def _decode_country_enum_constraints(
    country: str, constraints: Mapping[str, Any]
) -> dict[str, Any]:
    """Decode native numeric Enum indices for US/UK country models before resolution.

    Preserves numeric FIPS semantics for ``state_fips`` and ``county_fips``.
    Enum ordinals (``state_code``, ``state_name``, ``county``, ``region``,
    ``country``, ``local_authority``, ``brma``) are decoded with the installed
    country package's own enum classes. Without that package an ordinal has no
    meaning here, so it raises :class:`GeographyConflictError` rather than
    being read against a copy of another package's member order.
    """
    import numbers

    country_norm = country.lower()
    if country_norm == "us":
        try:
            from policyengine_us.tools.geography.block_resolver import (
                decode_us_enum_value,
            )

            return {k: decode_us_enum_value(k, v) for k, v in constraints.items()}
        except ImportError:
            pass
        decoded = dict(constraints)
        for key in ("state_code", "state_name", "county"):
            if key not in decoded:
                continue
            raw = decoded[key]
            if not (isinstance(raw, numbers.Integral) and not isinstance(raw, bool)):
                continue
            idx = int(raw)
            names: list[str] | None = None
            try:
                if key == "state_code":
                    from policyengine_us.variables.household.demographic.geographic.state_code import (
                        StateCode as enum_cls,
                    )

                    names = enum_cls._member_names_
                elif key == "state_name":
                    from policyengine_us.variables.household.demographic.geographic.state_name import (
                        StateName as enum_cls,
                    )

                    names = enum_cls._member_names_
                else:
                    try:
                        from policyengine_us.variables.household.demographic.geographic.county.county_enum import (
                            County as enum_cls,
                        )
                    except ImportError:
                        from policyengine_us.variables.household.demographic.geographic.county.county import (
                            County as enum_cls,
                        )
                    names = enum_cls._member_names_
            except ImportError:
                hint = (
                    "a county name string or 5-digit county_fips"
                    if key == "county"
                    else f"a {key} string"
                )
                raise GeographyConflictError(
                    f"Cannot decode numeric {key}={raw!r} without policyengine-us "
                    f"installed; pass {hint}."
                ) from None
            if 0 <= idx < len(names):
                decoded[key] = (
                    None if key == "county" and names[idx] == "UNKNOWN" else names[idx]
                )
            else:
                raise GeographyConflictError(f"Unknown {key}={raw!r}.")
        return decoded

    if country_norm == "uk":
        try:
            from policyengine_uk.utils.oa_resolver import decode_uk_enum_value

            return {k: decode_uk_enum_value(k, v) for k, v in constraints.items()}
        except ImportError:
            pass
        decoded = dict(constraints)
        uk_enum_keys = ("region", "country", "local_authority", "brma")
        if any(
            k in decoded
            and isinstance(decoded[k], numbers.Integral)
            and not isinstance(decoded[k], bool)
            for k in uk_enum_keys
        ):
            uk_tables: dict[str, list[str]] = {}
            try:
                from policyengine_uk.variables.household.demographic.country import (
                    Country,
                )
                from policyengine_uk.variables.household.demographic.geography import (
                    Region,
                )
                from policyengine_uk.variables.household.demographic.locations import (
                    BRMAName,
                    LocalAuthority,
                )

                uk_tables = {
                    "region": Region._member_names_,
                    "country": Country._member_names_,
                    "local_authority": LocalAuthority._member_names_,
                    "brma": BRMAName._member_names_,
                }
            except ImportError:
                pass
            for key in uk_enum_keys:
                if key not in decoded:
                    continue
                raw = decoded[key]
                if not (
                    isinstance(raw, numbers.Integral) and not isinstance(raw, bool)
                ):
                    continue
                names = uk_tables.get(key)
                if names is None:
                    raise GeographyConflictError(
                        f"Cannot decode numeric {key}={raw!r} without policyengine-uk "
                        f"installed; pass a {key} name string."
                    )
                idx = int(raw)
                if 0 <= idx < len(names):
                    decoded[key] = names[idx]
                else:
                    raise GeographyConflictError(f"Unknown {key}={raw!r}.")
        return decoded

    return dict(constraints)


def resolve_geography(
    country: str, constraints: Mapping[str, Any]
) -> ResolvedGeography:
    """Resolve coarse or exact geographic constraints for ``country`` ('us'/'uk').

    A US ``county_fips`` is the 5-digit state and county code. A county number
    without its state (1-3 digits) is not expanded from sibling fields; it
    raises :class:`GeographyConflictError`.
    """
    resolver = _get_country_resolver(country)
    decoded = _decode_country_enum_constraints(country, constraints)
    return resolver.resolve(decoded)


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
            import numbers

            from microcosm.geo.countries.us import (
                USGeographyResolver,
                _normalize_county_fips,
            )
            from policyengine_us.variables.household.demographic.geographic.county.county import (
                County,
            )

            def _legacy_pe_county(var_name: str, raw: Any) -> str | None:
                if raw is None:
                    return None
                if isinstance(raw, numbers.Integral) and not isinstance(raw, bool):
                    idx = int(raw)
                    if idx == 0:
                        return None
                    if 0 < idx < len(County._member_names_):
                        raw = County._member_names_[idx]
                    else:
                        raise GeographyConflictError(f"Unknown {var_name}={raw!r}.")
                return _normalize_county_fips(var_name, raw, county_resolver=None)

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
    constraints = _decode_country_enum_constraints(
        country, {k: household[k] for k in geo_keys}
    )
    resolved = resolver.resolve(constraints)

    out = dict(household)
    if resolved.is_passthrough or not model_supports_anchor:
        # Preserve passthrough territory fields or pre-spine model inputs,
        # forwarding the validated 5-digit legacy county_fips (preserving caller type)
        # and resolved state_code/state_fips when no effective state was supplied.
        resolved_cf = str(resolved.attributes.get("county_fips") or "").strip()
        needs_cf_rewrite = (
            country.lower() == "us"
            and not model_supports_anchor
            and "county_fips" in household
            and bool(resolved_cf)
            and str(constraints.get("county_fips") or "").strip().zfill(5)
            != resolved_cf
        )
        if needs_cf_rewrite:
            orig_hh_cf = household.get("county_fips")
            if (
                orig_hh_cf is not None
                and not isinstance(orig_hh_cf, (str, bytes, bool))
                and resolved_cf.isascii()
                and resolved_cf.isdigit()
            ):
                out["county_fips"] = int(resolved_cf)
            else:
                out["county_fips"] = resolved_cf
        if country.lower() == "us" and not model_supports_anchor and geo_keys:
            has_effective_state = False
            has_effective_state_fips = False
            for st_key in ("state_code", "state_name", "state_code_str", "state_fips"):
                st_val = constraints.get(st_key)
                if st_val is None or isinstance(st_val, bool):
                    continue
                if st_key == "state_fips":
                    try:
                        if int(st_val) > 0:
                            has_effective_state = True
                            has_effective_state_fips = True
                    except (TypeError, ValueError):
                        pass
                else:
                    st_txt = (
                        st_val.decode("utf-8")
                        if isinstance(st_val, bytes)
                        else str(st_val)
                    ).strip()
                    if st_txt and st_txt.upper() != "UNKNOWN":
                        has_effective_state = True
            if not has_effective_state:
                resolved_sc = str(resolved.attributes.get("state_code") or "").strip()
                if resolved_sc:
                    out["state_code"] = resolved_sc
            if not has_effective_state_fips:
                raw_rsf = resolved.attributes.get("state_fips")
                if raw_rsf is not None and not isinstance(raw_rsf, bool):
                    try:
                        rsf_i = int(raw_rsf)
                        if 1 <= rsf_i <= 99:
                            out["state_fips"] = rsf_i
                    except (TypeError, ValueError):
                        pass
        return out, resolved

    country_norm = country.lower()
    raw_cf_val = household.get("county_fips")
    is_full_non_text_county_fips = False
    if (
        country_norm == "us"
        and raw_cf_val is not None
        and not isinstance(raw_cf_val, (str, bytes, bool))
    ):
        try:
            cf_num = float(raw_cf_val)
            is_full_non_text_county_fips = (
                cf_num == cf_num and cf_num.is_integer() and int(cf_num) >= 1000
            )
        except (TypeError, ValueError):
            is_full_non_text_county_fips = True
    preserve_non_text_county_fips = is_full_non_text_county_fips
    preserve_us_non_zcta_zip = (
        country_norm == "us"
        and "zip_code" in geo_keys
        and bool(resolved.attributes.get("zip_code"))
        and resolved.attributes.get("zip_code") != resolved.attributes.get("zcta")
    )
    if preserve_us_non_zcta_zip:
        out["zip_code"] = str(resolved.attributes["zip_code"])
    preserve_uk_split_brma = False
    if country_norm == "uk" and "brma" in geo_keys:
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
        if key == "zip_code" and preserve_us_non_zcta_zip:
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
