"""Run a compatibility check's sample in a throwaway environment.

``compatibility_check`` starts this module with ``uv run`` in an environment
holding exactly the model wheel, the core and this checkout of .py. It
reads one request JSON (``python -m policyengine.provenance.compatibility_probe
request.json``) and writes the result to the request's ``result_path``:

- the installed model's variables, inputs and input aliases, read as the
  regional input audit reads them;
- for each H5 file, its household count, the sampled households' digest and
  the weighted totals of the headline variables over the sample.

The sample is loaded and simulated through .py, as a user's run would be. A
file within ``compatibility_parts.PART_BYTES`` is loaded whole and its sample
drawn from the result. A larger one is loaded a part at a time, and its
sample run from a file that holds only those households.
The model-version constructor asks for the bundle's data certificate, which
names another model while the check runs; inside this process only that
lookup is replaced (``replace_certificate_lookup``).

Importing this module loads no country model, so the parent process uses its
sampling functions too.
"""

from __future__ import annotations

import hashlib
import json
import math
import numbers
import sys
from collections.abc import Callable, Iterable
from importlib import metadata
from pathlib import Path
from typing import Any, Final, Optional, Union

SAMPLE_HOUSEHOLDS = 2000
SAMPLE_METHOD: Final = "sha256_rank_v1"
SAMPLE_SALT = "policyengine-compatibility-sample-v1"
#: The basis of the placeholder certificate the probe's model is built with.
CHECK_IN_PROGRESS_BASIS = "compatibility_check_in_progress"


class CompatibilityProbeError(ValueError):
    """The probe cannot report a complete result for its request."""


def installed_version(package: str) -> str:
    return metadata.version(package)


def canonical_household_id(value: Any) -> str:
    """Write a household ID as the decimal integer it holds."""
    if isinstance(value, bool):
        raise ValueError(f"Household ID {value!r} is not a whole number.")
    if isinstance(value, numbers.Integral):
        return str(int(value))
    if isinstance(value, numbers.Real):
        as_float = float(value)
        if math.isfinite(as_float) and as_float.is_integer():
            return str(int(as_float))
    raise ValueError(f"Household ID {value!r} is not a whole number.")


def _sample_rank(canonical_id: str) -> str:
    return hashlib.sha256(f"{SAMPLE_SALT}:{canonical_id}".encode()).hexdigest()


def sample_household_ids(
    household_ids: Iterable[Any], size: int = SAMPLE_HOUSEHOLDS
) -> list[int]:
    """Draw the check's sample: the ``size`` households ranked lowest.

    Each ID is written as a decimal integer and ranked by the SHA-256 hex
    digest of ``"policyengine-compatibility-sample-v1:<id>"``. The draw
    depends only on the IDs, not their order, and keeps every household when
    there are ``size`` or fewer. Returns the IDs as sorted integers.
    """
    canonical = [canonical_household_id(value) for value in household_ids]
    if len(set(canonical)) != len(canonical):
        raise ValueError("Household IDs repeat; the sample needs unique IDs.")
    ranked = sorted(
        canonical, key=lambda canonical_id: (_sample_rank(canonical_id), canonical_id)
    )
    return sorted(int(canonical_id) for canonical_id in ranked[:size])


def household_ids_sha256(household_ids: Iterable[Any]) -> str:
    """SHA-256 of the IDs as sorted decimal integers, one per line."""
    ordered = sorted(int(canonical_household_id(value)) for value in household_ids)
    return hashlib.sha256(
        "\n".join(str(value) for value in ordered).encode()
    ).hexdigest()


def replace_certificate_lookup() -> None:
    """Build this process's model versions without the bundle certificate.

    ``MicrosimulationModelVersion.__init__`` asks
    ``certify_data_release_compatibility`` whether the bundle's data is
    certified for the installed model. While a check runs it is not; the
    check itself is what may certify it. Only that lookup is replaced, and
    only in this process.
    """
    from policyengine.provenance.manifest import DataCertification
    from policyengine.tax_benefit_models.common import model_version

    def lookup(
        country_id: str,
        runtime_model_version: str,
        runtime_data_build_fingerprint: Optional[str] = None,
        runtime_core_version: Optional[str] = None,
    ) -> DataCertification:
        return DataCertification(
            compatibility_basis=CHECK_IN_PROGRESS_BASIS,
            certified_for_model_version=runtime_model_version,
        )

    model_version.certify_data_release_compatibility = lookup


def weighted_totals(
    output_dataset: Any, variable_entities: dict[str, str]
) -> dict[str, float]:
    """Sum each variable over its entity's rows, weighted by ``<entity>_weight``."""
    import pandas as pd

    totals = {}
    for variable, entity in variable_entities.items():
        frame = pd.DataFrame(getattr(output_dataset.data, entity))
        values = frame[variable].astype(float)
        weights = frame[f"{entity}_weight"].astype(float)
        totals[variable] = float((values * weights).sum())
    return totals


def _load_country(country: str) -> tuple[Callable[..., Any], Any]:
    import importlib

    replace_certificate_lookup()
    module = importlib.import_module(f"policyengine.tax_benefit_models.{country}")
    return module.create_datasets, module.model


def _model_surface(model_version: str, model_package: str):
    from policyengine.provenance.regional_input_surface import _model_surface

    return _model_surface(model_version, model_package=model_package)


def _simulate(
    dataset: Any,
    model: Any,
    household_ids: list[int],
    variables_by_entity: dict[str, list[str]],
) -> Any:
    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy

    filter_values: list[Union[str, int, float]] = list(household_ids)
    simulation = Simulation(
        dataset=dataset,
        tax_benefit_model_version=model,
        scoping_strategy=RowFilterStrategy(
            variable_name="household_id", variable_value=filter_values
        ),
        extra_variables=variables_by_entity,
    )
    simulation.run()
    return simulation.output_dataset


def run_probe(
    request: dict[str, Any],
    *,
    load_country: Optional[Callable[[str], tuple[Callable[..., Any], Any]]] = None,
    model_surface: Optional[Callable[[str, str], tuple[list, list, dict]]] = None,
    simulate: Optional[Callable[..., Any]] = None,
    load_every_part: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Load each file and simulate its sample under the installed model."""
    from policyengine.provenance import compatibility_parts

    load_every_part = load_every_part or compatibility_parts.load_every_part
    load_country = load_country or _load_country
    model_surface = model_surface or _model_surface
    simulate = simulate or _simulate
    model_package = request["model_package"]
    for package, requested in (
        (model_package, request["model_version"]),
        ("policyengine-core", request["core_version"]),
    ):
        installed = installed_version(package)
        if installed != requested:
            raise CompatibilityProbeError(
                f"The probe environment holds {package} {installed}, not {requested}."
            )
    country = request["country"]
    in_parts = set()
    for name, artifact in request["artifacts"].items():
        source = Path(artifact["path"])
        parts = compatibility_parts.part_count(source, country)
        if parts > 1:
            # Before this process imports the country model, so that the
            # process loading each part has the machine's memory.
            load_every_part(
                source,
                country,
                int(artifact["year"]),
                parts,
                Path(request["data_folder"]) / name / "parts",
            )
            in_parts.add(name)
    variables, inputs, aliases = model_surface(request["model_version"], model_package)
    create_datasets, model = load_country(country)
    headline = list(request["headline_variables"])
    variable_entities = {
        variable: model.get_variable(variable).entity for variable in headline
    }
    variables_by_entity: dict[str, list[str]] = {}
    for variable, entity in variable_entities.items():
        variables_by_entity.setdefault(entity, []).append(variable)
    artifacts = {}
    for name, artifact in request["artifacts"].items():
        path = Path(artifact["path"])
        data_folder = Path(request["data_folder"]) / name
        household_ids = None
        if name in in_parts:
            entities = compatibility_parts.ENTITIES[country]
            household_ids = compatibility_parts.stored_household_ids(path, entities)
            sample = sample_household_ids(household_ids, request["sample_size"])
            sample_path = data_folder / "sample" / path.name
            compatibility_parts.write_households(path, sample_path, entities, sample)
            path = sample_path
        created = create_datasets(
            datasets=[str(path)],
            years=[int(artifact["year"])],
            data_folder=str(data_folder),
            allow_unmanaged=True,
        )
        if len(created) != 1:
            raise CompatibilityProbeError(
                f"{name}: .py created {len(created)} datasets, not one."
            )
        (dataset,) = created.values()
        if household_ids is None:
            household_ids = dataset.data.household["household_id"].tolist()
            sample = sample_household_ids(household_ids, request["sample_size"])
        output = simulate(dataset, model, sample, variables_by_entity)
        artifacts[name] = {
            "households": len(household_ids),
            "sample_households": len(sample),
            "sample_household_ids_sha256": household_ids_sha256(sample),
            "totals": weighted_totals(output, variable_entities),
        }
    return {
        "model_version": installed_version(model_package),
        "core_version": installed_version("policyengine-core"),
        "policyengine_version": installed_version("policyengine"),
        "variables": variables,
        "inputs": inputs,
        "input_aliases": aliases,
        "artifacts": artifacts,
    }


def main(argv: Optional[list[str]] = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print(
            "usage: python -m policyengine.provenance.compatibility_probe REQUEST",
            file=sys.stderr,
        )
        return 2
    request = json.loads(Path(arguments[0]).read_text())
    result = run_probe(request)
    Path(request["result_path"]).write_text(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
