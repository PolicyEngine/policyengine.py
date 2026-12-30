"""Deterministic storage names for reproducible population requests."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd


def _table_digest(tables) -> str:
    digest = hashlib.sha256()
    for entity, table in sorted(tables.items()):
        frame = pd.DataFrame(table)
        schema = [(str(name), str(dtype)) for name, dtype in frame.dtypes.items()]
        digest.update(json.dumps([entity, len(frame), schema]).encode())
        rows = pd.util.hash_pandas_object(frame, index=True)
        digest.update(rows.to_numpy(dtype="<u8", copy=False).tobytes())
    return digest.hexdigest()


def _inputs(simulation, model, dataset) -> dict:
    from policyengine.utils.parametric_reforms import build_reform_dict

    if getattr(model, "country_code", None) == "us":
        # This also resolves external weights, legacy declarations and the
        # runtime, ignoring columns the country model does not consume.
        return dict(model._output_cache_identity(simulation))

    if dataset.data is None and hasattr(dataset, "load"):
        dataset.load()
    result: dict[str, Any] = {}
    if dataset.data is not None:
        tables = dataset.data.entity_data
        if simulation.scoping_strategy:
            tables = simulation.scoping_strategy.apply(
                entity_data=tables,
                group_entities=model.group_entities,
                year=dataset.year,
            )
        result["tables"] = _table_digest(tables)
    elif dataset.filepath and Path(dataset.filepath).is_file():
        with Path(dataset.filepath).open("rb") as stream:
            result["file"] = hashlib.file_digest(stream, "sha256").hexdigest()
    observed = getattr(dataset, "data_year_data", None)
    if observed is not None:
        result["observed"] = _table_digest(observed.entity_data)
    # Period order matters for overlapping parameter assignments.
    reforms = []
    for reform in (simulation.policy, simulation.dynamic):
        changes = build_reform_dict(reform) or {}
        reforms.append(
            [(name, list(periods.items())) for name, periods in changes.items()]
        )
    result["reforms"] = reforms
    if hasattr(model, "resolve_entity_variables"):
        result["variables"] = list(model.resolve_entity_variables(simulation).items())
    return result


def output_cache_key(simulation) -> str | None:
    """Return None when the request must run without shared reuse."""
    from policyengine import __version__

    model, dataset = simulation.tax_benefit_model_version, simulation.dataset
    if any(
        getattr(reform, "simulation_modifier", None) is not None
        for reform in (simulation.policy, simulation.dynamic)
    ):
        return None
    if dataset is None or model is None or not model._should_cache_output():
        return str(simulation.storage_id)

    country = getattr(model, "country_code", None)
    if country == "us":
        model._validate_cached_output()
    scope = simulation.scoping_strategy
    try:
        inputs = _inputs(simulation, model, dataset)
        identity = [
            __version__,
            country,
            type(model).__module__,
            type(model).__qualname__,
            model.model.id,
            model.version,
            model.data_package.model_dump(mode="json") if model.data_package else None,
            model.data_certification.model_dump(mode="json")
            if model.data_certification
            else None,
            dataset.name,
            str(Path(dataset.filepath).resolve().parent) if dataset.filepath else None,
            dataset.year,
            getattr(dataset, "data_year", None),
            getattr(dataset, "metadata", {}),
            inputs,
            scope.model_dump(mode="json") if scope else None,
            simulation.extra_variables,
            simulation.storage_id[len(simulation.id) :],
        ]
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    except (TypeError, NotImplementedError):
        # An extension may carry opaque metadata or non-hashable columns.
        return None
    return "simulation-" + hashlib.sha256(encoded.encode()).hexdigest()
