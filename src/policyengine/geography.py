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

_US_STATE_CODE_ENUM_NAMES: tuple[str, ...] = (
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
    "GU",
    "MP",
    "PW",
    "PR",
    "VI",
    "AA",
    "AE",
    "AP",
)
_US_STATE_NAME_ENUM_NAMES: tuple[str, ...] = (
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DC",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "GU",
    "MP",
    "PW",
    "PR",
    "VI",
    "AA",
    "AE",
    "AP",
)
_UK_REGION_ENUM_NAMES: tuple[str, ...] = (
    "UNKNOWN",
    "NORTH_EAST",
    "NORTH_WEST",
    "YORKSHIRE",
    "EAST_MIDLANDS",
    "WEST_MIDLANDS",
    "EAST_OF_ENGLAND",
    "LONDON",
    "SOUTH_EAST",
    "SOUTH_WEST",
    "WALES",
    "SCOTLAND",
    "NORTHERN_IRELAND",
)
_UK_COUNTRY_ENUM_NAMES: tuple[str, ...] = (
    "ENGLAND",
    "NORTHERN_IRELAND",
    "SCOTLAND",
    "WALES",
    "UNKNOWN",
)


def _decode_country_enum_constraints(
    country: str, constraints: Mapping[str, Any]
) -> dict[str, Any]:
    """Decode native numeric Enum indices for US/UK country models before resolution.

    Preserves numeric FIPS semantics for ``state_fips`` and ``county_fips``.
    Decodes ``state_code``, ``state_name``, ``region``, and ``country`` ordinals
    even when optional country-model packages are not installed, and raises
    :class:`GeographyConflictError` rather than silently misinterpreting a
    numeric ``county``/``brma``/``local_authority`` ordinal if its enum table
    is unavailable.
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
            names: tuple[str, ...] | list[str] | None = None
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
                if key == "state_code":
                    names = _US_STATE_CODE_ENUM_NAMES
                elif key == "state_name":
                    names = _US_STATE_NAME_ENUM_NAMES
                else:
                    raise GeographyConflictError(
                        f"Cannot decode numeric {key}={raw!r} without policyengine-us "
                        f"installed; pass a county name string or 5-digit county_fips."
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
            uk_tables: dict[str, tuple[str, ...] | list[str]] = {
                "region": _UK_REGION_ENUM_NAMES,
                "country": _UK_COUNTRY_ENUM_NAMES,
            }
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
    """Resolve coarse or exact geographic constraints for ``country`` ('us'/'uk')."""
    resolver = _get_country_resolver(country)
    decoded = _decode_country_enum_constraints(country, constraints)
    if country.lower() == "us" and "county_fips" in decoded:
        decoded = _expand_us_short_county(decoded, resolver)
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


def _expand_us_short_county(
    constraints: dict[str, Any], resolver: Any
) -> dict[str, Any]:
    """Expand a 1-3 digit US county_fips using state or sibling constraints."""
    raw_cf = constraints.get("county_fips")
    if raw_cf is None or isinstance(raw_cf, bool):
        return constraints
    s = (raw_cf.decode("utf-8") if isinstance(raw_cf, bytes) else str(raw_cf)).strip()
    if "." in s:
        head, _, tail = s.partition(".")
        if head.isascii() and head.isdigit() and tail and set(tail) == {"0"}:
            s = head
    if not (1 <= len(s) <= 3 and s.isascii() and s.isdigit() and int(s) > 0):
        return constraints
    suf_i = int(s)
    from microcosm.geo.countries.us import (
        CT_PLANNING_REGION_TO_LEGACY_COUNTY_FIPS,
        OUTLYING_TERRITORY_COUNTY_FIPS,
        STATE_CODE_TO_FIPS,
        STATE_FULL_NAME_TO_FIPS,
        _known_zcta_set,
        _unpopulated_zcta_jurisdictions,
        load_us_spine,
    )

    # 1. Explicit state in sibling constraints takes priority.
    sf_ctx: int | None = None
    raw_sf = constraints.get("state_fips")
    if raw_sf is not None and not isinstance(raw_sf, bool):
        try:
            sf_s = (
                raw_sf.decode("utf-8") if isinstance(raw_sf, bytes) else str(raw_sf)
            ).strip()
            if "." in sf_s:
                h, _, t = sf_s.partition(".")
                if h.isascii() and h.isdigit() and t and set(t) == {"0"}:
                    sf_s = h
            iv = int(sf_s)
            if 1 <= iv <= 99:
                sf_ctx = iv
        except (TypeError, ValueError):
            pass
    if sf_ctx is None:
        for sk in ("state_code", "state_name", "state_code_str"):
            val = constraints.get(sk)
            if val is not None:
                tok = (
                    (val.decode("utf-8") if isinstance(val, bytes) else str(val))
                    .strip()
                    .upper()
                )
                sf_ctx = (
                    STATE_CODE_TO_FIPS.get(tok)
                    or STATE_FULL_NAME_TO_FIPS.get(tok)
                    or STATE_FULL_NAME_TO_FIPS.get(tok.replace("_", " "))
                )
                if sf_ctx is not None:
                    break
    if sf_ctx is not None:
        return {**constraints, "county_fips": f"{sf_ctx:02d}{suf_i:03d}"}

    # 2. Otherwise check sibling constraints (e.g. in_nyc=True or cross-state ZIP).
    other = {k: v for k, v in constraints.items() if k != "county_fips"}
    if not other or not any(
        not (isinstance(v, bool) and v is False) for v in other.values()
    ):
        return constraints
    import numpy as np

    spine = load_us_spine(None)
    cf_vals = np.unique(spine.int_columns["county_fips"])
    cand_set = {
        int(cf_i) // 1000
        for cf_i in cf_vals.tolist()
        if cf_i >= 1000 and int(cf_i) % 1000 == suf_i
    }
    for extra_cf in (
        *CT_PLANNING_REGION_TO_LEGACY_COUNTY_FIPS.keys(),
        *OUTLYING_TERRITORY_COUNTY_FIPS,
    ):
        ti = int(extra_cf)
        if ti % 1000 == suf_i:
            cand_set.add(ti // 1000)
    cand_states = sorted(cand_set)
    matches: list[tuple[int, str]] = []
    for sf_cand in cand_states:
        cf_cand = f"{sf_cand:02d}{suf_i:03d}"
        try:
            resolver.resolve({**other, "county_fips": cf_cand})
            matches.append((sf_cand, cf_cand))
        except GeographyConflictError:
            continue
    if len(matches) == 1:
        return {**constraints, "county_fips": matches[0][1]}
    if len(matches) > 1:
        known_zctas = _known_zcta_set(getattr(resolver, "_spine_path", None))
        unpop_zctas = _unpopulated_zcta_jurisdictions(
            getattr(resolver, "_spine_path", None)
        )

        def _parse_canonical_postal5(raw_val: Any) -> int | None:
            if raw_val is None or isinstance(raw_val, bool):
                return None
            text = (
                raw_val.decode("utf-8") if isinstance(raw_val, bytes) else str(raw_val)
            ).strip()
            if not text or text.upper() == "UNKNOWN":
                return None
            if "." in text:
                h, _, t = text.partition(".")
                if h.isascii() and h.isdigit() and t and set(t) == {"0"}:
                    text = h
            if "-" in text:
                lead, _, tail = text.partition("-")
                if (
                    len(lead) == 5
                    and lead.isascii()
                    and lead.isdigit()
                    and len(tail) == 4
                    and tail.isascii()
                    and tail.isdigit()
                ):
                    text = lead
            if len(text) <= 5 and text.isascii() and text.isdigit():
                val_i = int(text)
                return val_i if val_i > 0 else None
            return None

        zcta_i = _parse_canonical_postal5(other.get("zcta"))
        has_exact = zcta_i is not None
        zip_is_prefix = False
        zip_i = _parse_canonical_postal5(other.get("zip_code"))
        if zip_i is not None:
            if zip_i in known_zctas or zip_i in unpop_zctas:
                has_exact = True
            elif 1 <= zip_i <= 99950:
                zip_is_prefix = True
        raw_zip3 = other.get("three_digit_zip_code")
        zip3_text = (
            ""
            if raw_zip3 is None or isinstance(raw_zip3, bool)
            else (
                raw_zip3.decode("utf-8")
                if isinstance(raw_zip3, bytes)
                else str(raw_zip3)
            ).strip()
        )
        has_zip3 = bool(zip3_text) and zip3_text.upper() != "UNKNOWN"
        if (has_zip3 and not has_exact) or (zip_is_prefix and not has_exact):
            raise GeographyConflictError(
                f"Ambiguous 3-digit ZIP prefix constraints with short "
                f"county_fips={s!r} span multiple states "
                f"({', '.join(cf_m for _, cf_m in matches)}); supply "
                "state_code or 5-digit county_fips."
            )
        return {**constraints, "county_fips": matches[0][1]}
    return constraints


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
    expanded_short_cf: str | None = None
    if country.lower() == "us" and "county_fips" in constraints:
        orig_cf = constraints.get("county_fips")
        constraints = _expand_us_short_county(constraints, resolver)
        if constraints.get("county_fips") != orig_cf:
            expanded_short_cf = str(constraints["county_fips"])
    resolved = resolver.resolve(constraints)

    out = dict(household)
    if resolved.is_passthrough or not model_supports_anchor:
        # Preserve passthrough territory fields or pre-spine model inputs,
        # forwarding the validated 5-digit legacy county_fips (preserving caller type)
        # and resolved state_code/state_fips when no effective state was supplied.
        resolved_cf = str(
            resolved.attributes.get("county_fips") or expanded_short_cf or ""
        ).strip()
        needs_cf_rewrite = (
            country.lower() == "us"
            and "county_fips" in household
            and (
                expanded_short_cf is not None
                or (
                    not model_supports_anchor
                    and bool(resolved_cf)
                    and str(constraints.get("county_fips") or "").strip().zfill(5)
                    != resolved_cf
                )
            )
        )
        if needs_cf_rewrite and resolved_cf:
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
