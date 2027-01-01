"""Save a current-law run's values, and supply them to a paired reform run.

A reform simulation calculates current-law values for some of its formulas
on a current-law simulation of the same population: the variables the
country package declares with ``current_law_read = True``. A run with no
policy and no dynamic over the same dataset gives the same values.

A run with no policy and no dynamic, asked to with
``Simulation.store_current_law_values``, exports those values with
policyengine-core's ``export_current_law_values`` and saves them beside its
output, in ``<storage id>.current-law-values.h5`` (core's format, with the
record :func:`current_law_values_record` gives in the root attribute
``policyengine_current_law_values``).

A reform run whose ``Simulation.current_law_source`` names that run checks
the saved file (:func:`values_for_reform_run`) and gives the values to its
country simulation with core's ``Simulation.supply_current_law_values``.
Core checks that every entity's IDs match and leaves every other check on
where the values came from to the caller; .py makes them here. When a check
fails, the file is missing or core refuses the values, the run goes on
without them, calculating them as a run with no source does, and logs one
warning on this module's logger. ``Simulation.current_law_values_supply``
records what happened. A reform run never runs, loads or saves its source.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import uuid
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import h5py

from .model_version import output_dataset_filepath

if TYPE_CHECKING:
    from policyengine_core.simulations import CurrentLawValues
    from policyengine_core.simulations import Simulation as CountrySimulation

    from policyengine.core.simulation import Simulation

logger = logging.getLogger(__name__)

RECORD_ATTRIBUTE = "policyengine_current_law_values"
"""The root attribute of a values file that holds .py's record, as JSON."""

RECORD_FORMAT_VERSION = 1
"""The version of the record this .py writes, and the only one it reads."""

_COUNTRIES = ("us", "uk")
"""The countries whose runs save and supply current-law values."""

_UK_RUNTIME_PACKAGES = ("policyengine", "policyengine-uk", "policyengine-core")


def current_law_values_filepath(simulation: Simulation) -> Path:
    """Where a run's current-law values are saved: beside its output file.

    That is the input dataset's folder, or the temporary folder for a dataset
    held only in memory (see ``output_dataset_filepath``).
    """
    return output_dataset_filepath(simulation).with_name(
        f"{simulation.storage_id}.current-law-values.h5"
    )


def _saves_current_law_values(simulation: Simulation) -> bool:
    return (
        simulation.store_current_law_values
        and _country_code(simulation) in _COUNTRIES
        and simulation.policy is None
        and simulation.dynamic is None
    )


def current_law_values_missing(simulation: Simulation) -> bool:
    """Whether a run asked to store its current-law values has no usable file of them.

    That is no file, one that cannot be read, or one whose record differs
    from this run's (saved by other package versions, for example): every
    reform run would refuse such a file. Only a US or UK run with no policy
    and no dynamic saves values; for any other run this is ``False``.
    """
    if not _saves_current_law_values(simulation):
        return False
    try:
        _, record = _read_saved_values(simulation)
    except _CheckFailed:
        return True
    return record != current_law_values_record(simulation)


def _runtime_packages(simulation: Simulation) -> dict[str, str]:
    country = _country(simulation)
    if country == "us":
        from policyengine.tax_benefit_models.us.model import _us_runtime_versions

        return _us_runtime_versions()
    return {name: metadata.version(name) for name in _UK_RUNTIME_PACKAGES}


def _country_code(simulation: Simulation) -> Optional[str]:
    return getattr(simulation.tax_benefit_model_version, "country_code", None)


def _country(simulation: Simulation) -> str:
    country = _country_code(simulation)
    if country not in _COUNTRIES:
        raise ValueError(
            f"Current-law values are saved and supplied only for US and UK runs, "
            f"not for {country!r}."
        )
    return country


def _country_settings(simulation: Simulation) -> dict[str, Any]:
    """Settings, besides the policy and dynamic, that change current law's values.

    US: the SPM selection, which a reform run's current-law copy shares with
    the run. UK: none, since .py takes the capital gains realisation response
    settings only from the policy and the dynamic, which a source leaves
    empty.
    """
    if _country(simulation) == "us":
        return {"spm_config": simulation.spm_config}
    return {}


def _as_json(value: Any) -> Any:
    """``value`` as JSON reads it back, so a saved record compares with a new one."""
    return json.loads(json.dumps(value, sort_keys=True))


def current_law_values_record(simulation: Simulation) -> dict[str, Any]:
    """What .py records with a run's current-law values, for the checks.

    The source run's ID is core's ``source_run_id``, so it is not repeated.
    """
    scoping_strategy = simulation.scoping_strategy
    return _as_json(
        {
            "format_version": RECORD_FORMAT_VERSION,
            "country": _country(simulation),
            "year": simulation.dataset.year,
            "dataset_name": simulation.dataset.name,
            "scoping_strategy": (
                scoping_strategy.model_dump(mode="json")
                if scoping_strategy is not None
                else None
            ),
            "runtime_packages": _runtime_packages(simulation),
            "country_settings": _country_settings(simulation),
        }
    )


def export_current_law_run_values(
    simulation: Simulation, country_simulation: CountrySimulation
) -> None:
    """Export a current-law run's values, when it is asked to store them.

    Called once a run has calculated its outputs. Keeps the values in
    ``simulation._current_law_values`` until ``save()`` writes them, and
    clears what an earlier run kept. A run with a policy or a dynamic exports
    nothing. Either way, ``save()`` then removes a values file an earlier run
    saved under the same ``storage_id``.

    Core refuses to export from a simulation that compares with current law,
    so the values come from ``country_simulation.current_law_simulation()``:
    the simulation itself when it does not compare (a US run with no
    policy), and otherwise its current-law simulation (the copy
    policyengine-uk gives a UK simulation built without a reform, which
    calculates the values a second time). Core's errors propagate.
    """
    simulation._current_law_values = None
    simulation._replaces_saved_current_law_values = True
    if not _saves_current_law_values(simulation):
        return
    from policyengine_core.simulations import export_current_law_values

    simulation._current_law_values = export_current_law_values(
        country_simulation.current_law_simulation(),
        period=simulation.dataset.year,
        source_run_id=simulation.storage_id,
    )


def remove_replaced_current_law_values(simulation: Simulation) -> None:
    """Remove an earlier run's values file before a new run's output is saved.

    Called before the output file is written, so an output never has another
    run's values beside it, even if saving stops part way. Saving the same
    run again, or a loaded output, removes nothing.
    """
    if not simulation._replaces_saved_current_law_values:
        return
    try:
        current_law_values_filepath(simulation).unlink(missing_ok=True)
    except OSError as error:
        # The values file's name is longer than the output's. If it is too
        # long for the file system, no values file can exist.
        if error.errno != errno.ENAMETOOLONG:
            raise
    simulation._replaces_saved_current_law_values = False


def save_current_law_values(simulation: Simulation) -> None:
    """Write the values a run exported beside its output, with .py's record.

    The file is written under a name of its own in the same folder and then
    moved into place, so a reader never sees a part-written file.
    """
    values = simulation._current_law_values
    if values is None:
        return
    destination = current_law_values_filepath(simulation)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Not named after the destination, whose name may already be as long as the
    # file system allows.
    partial = destination.with_name(f"current-law-values.{uuid.uuid4().hex}.partial")
    try:
        values.save(partial)
        with h5py.File(partial, "a") as file:
            file.attrs[RECORD_ATTRIBUTE] = json.dumps(
                current_law_values_record(simulation), sort_keys=True
            )
        os.replace(partial, destination)
    finally:
        if partial.exists():
            partial.unlink()
    simulation._current_law_values = None


class _CheckFailed(Exception):
    def __init__(self, check: str, detail: str):
        super().__init__(detail)
        self.check = check
        self.detail = detail


def _record_failure(simulation: Simulation, check: str, detail: str) -> None:
    """Record that a reform run goes on without its source's values, and log why."""
    from policyengine.core.simulation import CurrentLawValuesSupply

    source = simulation.current_law_source
    simulation.current_law_values_supply = CurrentLawValuesSupply(
        source_run_id=source.storage_id,
        supplied=False,
        failed_check=check,
        detail=detail,
    )
    logger.warning(
        "Simulation run %s went on without supplied current-law values from "
        "simulation run %s: check %s failed: %s",
        simulation.storage_id,
        source.storage_id,
        check,
        detail,
    )


def _read_saved_values(source: Simulation) -> tuple[CurrentLawValues, dict]:
    from policyengine_core.simulations import CurrentLawValues

    path = current_law_values_filepath(source)
    try:
        status_before = path.stat()
        values = CurrentLawValues.load(path)
        with h5py.File(path, "r") as file:
            raw_record = file.attrs.get(RECORD_ATTRIBUTE)
        record = json.loads(raw_record) if raw_record is not None else None
        status_after = path.stat()
    except FileNotFoundError as error:
        raise _CheckFailed(
            "values_saved", f"the source run saved no current-law values at {path}"
        ) from error
    except Exception as error:
        # Core raises whatever reading a damaged or foreign file raises, such
        # as AttributeError for a manifest that is not an object. None of it
        # may stop the reform run, which can calculate the values itself.
        raise _CheckFailed(
            "values_saved",
            f"the values file at {path} could not be read: "
            f"{type(error).__name__}: {error}",
        ) from error
    if (
        not os.path.samestat(status_before, status_after)
        or status_before.st_mtime_ns != status_after.st_mtime_ns
    ):
        # Core and .py each open the file, so the values and the record may
        # come from different files.
        raise _CheckFailed(
            "values_saved", f"the values file at {path} changed while it was read"
        )
    if not isinstance(record, dict):
        raise _CheckFailed(
            "values_saved", f"the values file at {path} has no .py record"
        )
    if record.get("format_version") != RECORD_FORMAT_VERSION:
        raise _CheckFailed(
            "values_saved",
            f"the values file at {path} has record version "
            f"{record.get('format_version')!r}; this .py reads version "
            f"{RECORD_FORMAT_VERSION}",
        )
    return values, record


def _compare(check: str, field: str, saved: Any, expected: Any) -> None:
    if saved != expected:
        raise _CheckFailed(
            check,
            f"the source run's {field} is {saved!r}, and this run's is {expected!r}",
        )


def _checked_values(simulation: Simulation) -> CurrentLawValues:
    source = simulation.current_law_source
    if source.policy is not None or source.dynamic is not None:
        raise _CheckFailed(
            "source_is_current_law", "the source run has a policy or a dynamic"
        )
    values, record = _read_saved_values(source)
    expected = current_law_values_record(simulation)
    for field in ("dataset_name", "year", "scoping_strategy"):
        _compare("same_dataset_and_year", field, record.get(field), expected[field])
    _compare(
        "same_model_version",
        "runtime_packages",
        record.get("runtime_packages"),
        expected["runtime_packages"],
    )
    _compare(
        "same_country_settings",
        "country_settings",
        record.get("country_settings"),
        expected["country_settings"],
    )
    return values


def values_for_reform_run(simulation: Simulation) -> Optional[CurrentLawValues]:
    """The values saved by a reform run's source, once they pass the checks.

    For a simulation with a ``current_law_source``, the checks, in order:
    ``source_is_current_law`` (the source has no policy and no dynamic),
    ``values_saved`` (its values file exists, core reads it, and it holds
    .py's record), ``same_dataset_and_year`` (dataset name, year and scoping
    strategy), ``same_model_version`` (the versions of .py, core, the country
    package and, for the US, spm-calculator) and ``same_country_settings``.
    At the first failure it records the failure and returns ``None``. It
    never runs, loads or saves the source.
    """
    try:
        return _checked_values(simulation)
    except _CheckFailed as failure:
        _record_failure(simulation, failure.check, failure.detail)
        return None


def supply_current_law_run_values(
    simulation: Simulation, country_simulation: CountrySimulation
) -> None:
    """Give a paired reform run's country simulation its source's values.

    Called once the country simulation holds every input core compares the
    values with. Core refuses values that do not fit the population
    (``population_matches``: entity IDs that differ, an array of another
    length, or Enum members the variable does not have) and values given to a
    branch or once it has built the current-law copy itself
    (``supply_accepted``), leaving the simulation as it was. A run with no
    source is left as it is.
    """
    source = simulation.current_law_source
    if source is None:
        return
    values = values_for_reform_run(simulation)
    if values is None:
        return
    from policyengine_core.errors import CurrentLawValuesMismatchError

    from policyengine.core.simulation import CurrentLawValuesSupply

    try:
        country_simulation.supply_current_law_values(values)
    except CurrentLawValuesMismatchError as error:
        _record_failure(simulation, "population_matches", str(error))
        return
    except ValueError as error:
        _record_failure(simulation, "supply_accepted", str(error))
        return
    simulation.current_law_values_supply = CurrentLawValuesSupply(
        source_run_id=source.storage_id, supplied=True
    )


def confirm_current_law_values_used(
    simulation: Simulation, country_simulation: CountrySimulation
) -> None:
    """Record values supplied to a simulation that did not compare with current law.

    Core uses supplied values only while the simulation compares with current
    law; a US policy with no parameter values builds one that does not.
    """
    supply = simulation.current_law_values_supply
    if supply is None or not supply.supplied:
        return
    if country_simulation.compares_with_current_law:
        return
    _record_failure(
        simulation,
        "run_compares_with_current_law",
        "the run's simulation does not compare with current law, so it read "
        "no current-law values",
    )
