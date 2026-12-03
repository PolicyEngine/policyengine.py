"""LLM narration of a structured :class:`Derivation`.

This is the only piece of the derivations API that makes a network call. It
is kept in its own module so that callers who only want the deterministic
structured tree don't drag a network/LLM dependency into the import graph.

LiteLLM is imported lazily inside the call so that ``import
policyengine.derivations`` doesn't require any LLM credentials to succeed.
"""

from __future__ import annotations

import os
import sys
from threading import RLock
from typing import Any

from .trace import Derivation

# Share one reentrant lock across reloads/module aliases so overlapping cold
# imports serialize their import-time ``os.getcwd()`` cleanup.
_LITELLM_IMPORT_LOCK = vars(sys).setdefault(
    "_policyengine_derivations_litellm_import_lock", RLock()
)


def _import_litellm() -> Any:
    """Import LiteLLM without keeping any ``os.getcwd()`` entry it appends."""
    with _LITELLM_IMPORT_LOCK:
        try:
            cwd: str | None = os.getcwd()
        except OSError:
            cwd = None
        existing_cwd_count = sys.path.count(cwd) if cwd is not None else 0
        try:
            import litellm  # noqa: PLC0415 — lazy import keeps the base module light
        finally:
            if cwd is not None:
                # LiteLLM's proxy CLI module appends ``os.getcwd()`` to
                # ``sys.path`` at import time, leaking checkout paths into
                # isolated environments. Remove only extra occurrences so
                # unrelated ``sys.path`` edits survive.
                extra = sys.path.count(cwd) - existing_cwd_count
                while extra > 0:
                    for idx in range(len(sys.path) - 1, -1, -1):
                        if sys.path[idx] == cwd:
                            del sys.path[idx]
                            break
                    extra -= 1
        return litellm


DEFAULT_MODEL = "claude-sonnet-5-5"
# Low effort plus a short narrative still needs room for thinking tokens.
DEFAULT_MAX_TOKENS = 4096


def _model_options(
    model: str, max_tokens: int | None, temperature: float | None, *, litellm: Any
) -> dict[str, Any]:
    if model in (DEFAULT_MODEL, f"anthropic/{DEFAULT_MODEL}"):
        if temperature is not None:
            raise ValueError("Sonnet 5.5 narration does not support temperature.")
        if getattr(litellm, "drop_params", False):
            raise ValueError(
                "LiteLLM can drop Sonnet 5.5's low-effort output_config. "
                "Disable LITELLM_DROP_PARAMS and set litellm.drop_params=False "
                "before requesting narration."
            )
        # LiteLLM merges global Anthropic defaults after request arguments.
        config = litellm.AnthropicConfig.get_config()
        sampling_parameters = [
            name
            for name in ("temperature", "top_p", "top_k")
            if config.get(name) is not None
        ]
        if sampling_parameters:
            raise ValueError(
                "Sonnet 5.5 narration does not support LiteLLM AnthropicConfig "
                f"sampling settings: {', '.join(sampling_parameters)}. "
                "Clear these settings before requesting narration."
            )
        return {
            "max_tokens": DEFAULT_MAX_TOKENS if max_tokens is None else max_tokens,
            "custom_llm_provider": "anthropic",
            # Pass the native option: reasoning_effort can add legacy thinking
            # parameters in LiteLLM's provider translation.
            "output_config": {"effort": "low"},
        }
    return {
        "max_tokens": 500 if max_tokens is None else max_tokens,
        "temperature": 0.0 if temperature is None else temperature,
    }


def _response_text(response: Any) -> str:
    if response.choices:
        choice = response.choices[0]
        if choice.finish_reason in ("refusal", "content_filter"):
            raise ValueError("The narration model refused the request.")
        # LiteLLM combines Anthropic text blocks and keeps thinking separately.
        content = choice.message.content
        if isinstance(content, str) and (text := content.strip()):
            return text
    raise ValueError("The narration model returned no text.")


def _build_prompt(
    derivation: Derivation,
    *,
    country: str | None,
    household_summary: str | None,
    extra_context: str | None,
    trace_max_depth: int,
) -> str:
    header_lines = [
        "You are summarizing how PolicyEngine derived a single variable's value "
        "for one household.",
        "",
        f"VARIABLE: {derivation.variable}",
        f"PERIOD: {derivation.period}",
        f"REFERENCE VALUE: {derivation.value}",
    ]
    if country:
        header_lines.insert(3, f"COUNTRY: {country.upper()}")
    if household_summary:
        header_lines.append(f"HOUSEHOLD: {household_summary}")
    if extra_context:
        header_lines.append("")
        header_lines.append(extra_context)

    trace_text = derivation.trace_text(max_depth=trace_max_depth)
    instructions = (
        "Write a 3-5 sentence narrative explaining how PolicyEngine arrived at "
        "this value. Reference the most important intermediate quantities by "
        "name and amount. Be concrete and quantitative. Plain prose, no "
        "headers, no bullet lists."
    )
    return (
        "\n".join(header_lines) + "\n\nPolicyEngine computation trace "
        "(indented dependency tree, non-zero nodes only):\n```\n"
        + trace_text
        + "\n```\n\n"
        + instructions
        + "\n"
    )


def narrate(
    derivation: Derivation,
    *,
    country: str | None = None,
    household_summary: str | None = None,
    extra_context: str | None = None,
    model: str = DEFAULT_MODEL,
    max_tokens: int | None = None,
    temperature: float | None = None,
    trace_max_depth: int = 8,
) -> str:
    """Synchronously ask an LLM to narrate this derivation.

    Imports LiteLLM lazily so that ``import policyengine.derivations`` has no
    LLM dependency. Install ``policyengine[narration]`` to enable this feature.
    Sonnet 5.5 uses low effort and a 4,096-token total budget by default.
    You can override that budget. Keep global LiteLLM AnthropicConfig sampling
    settings unset and ``drop_params`` false for Sonnet 5.5.
    For other models, narration passes ``max_tokens=500`` and ``temperature=0.0``
    to LiteLLM by default and passes explicit overrides when supplied. LiteLLM
    and the selected model must support the supplied values.
    Returns the model's response text. Raises ``ValueError`` on refusal, an
    empty response, or incompatible Sonnet options.
    """
    litellm = _import_litellm()

    prompt = _build_prompt(
        derivation,
        country=country,
        household_summary=household_summary,
        extra_context=extra_context,
        trace_max_depth=trace_max_depth,
    )
    response = litellm.completion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        **_model_options(model, max_tokens, temperature, litellm=litellm),
    )
    return _response_text(response)


async def narrate_async(
    derivation: Derivation,
    *,
    country: str | None = None,
    household_summary: str | None = None,
    extra_context: str | None = None,
    model: str = DEFAULT_MODEL,
    max_tokens: int | None = None,
    temperature: float | None = None,
    trace_max_depth: int = 8,
) -> str:
    """Asynchronously ask an LLM to narrate this derivation.

    See :func:`narrate` for Sonnet 5.5 options and response handling.
    For other models, narration passes ``max_tokens=500`` and ``temperature=0.0``
    to LiteLLM by default and passes explicit overrides when supplied. LiteLLM
    and the selected model must support the supplied values.
    """
    litellm = _import_litellm()

    prompt = _build_prompt(
        derivation,
        country=country,
        household_summary=household_summary,
        extra_context=extra_context,
        trace_max_depth=trace_max_depth,
    )
    response: Any = await litellm.acompletion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        **_model_options(model, max_tokens, temperature, litellm=litellm),
    )
    return _response_text(response)
