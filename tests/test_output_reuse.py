import gc
import subprocess
import sys
import weakref
from pathlib import Path

import h5py
import pytest

from policyengine.core import (
    Dynamic,
    Policy,
    Simulation,
    TaxBenefitModel,
    TaxBenefitModelVersion,
)
from policyengine.core.dataset import Dataset
from policyengine.core.simulation import _cache
from policyengine.tax_benefit_models.common.model_version import output_dataset_filepath


class TinyModel(TaxBenefitModelVersion):
    runs: int = 0

    def run(self, simulation):
        self.runs += 1
        simulation.output_dataset = simulation.dataset.model_copy(
            update={"filepath": str(output_dataset_filepath(simulation))}
        )
        return simulation

    def save(self, simulation):
        with h5py.File(simulation.output_dataset.filepath, "x") as stream:
            stream["year"] = simulation.dataset.year

    def load(self, simulation):
        path = output_dataset_filepath(simulation)
        with h5py.File(path) as stream:
            assert stream["year"][()] == simulation.dataset.year
        simulation.output_dataset = simulation.dataset.model_copy(
            update={"filepath": str(path)}
        )


def request(directory):
    return Simulation(
        dataset=Dataset(
            name="tiny", description="", year=2026, filepath=str(directory / "input")
        ),
        tax_benefit_model_version=TinyModel(
            model=TaxBenefitModel(id="tiny"), version="1"
        ),
    )


def test_fresh_requests(tmp_path):
    first, second = request(tmp_path), request(tmp_path)
    first.ensure()
    second.ensure()
    assert first.id != second.id
    assert first.tax_benefit_model_version.runs == 1
    assert second.tax_benefit_model_version.runs == 0
    assert first.output_dataset is second.output_dataset
    assert len(list(tmp_path.glob("*.h5"))) == 1


def test_fresh_processes(tmp_path):
    for runs in (1, 0):
        subprocess.run([sys.executable, __file__, str(tmp_path), str(runs)], check=True)
    assert len(list(tmp_path.glob("*.h5"))) == 1


def test_cache_releases_outputs(tmp_path):
    first = request(tmp_path)
    first.ensure()
    output = weakref.ref(first.output_dataset)
    assert _cache.get(first.cache_key) is not None
    del first
    gc.collect()
    assert output() is None
    restored = request(tmp_path)
    restored.ensure()
    assert restored.tax_benefit_model_version.runs == 0
    assert restored.output_dataset is not None


@pytest.mark.parametrize("field", ["year", "name", "version", "variables", "file"])
def test_changed_input_runs_again(tmp_path, field):
    first = request(tmp_path)
    first.ensure()
    other = request(tmp_path)
    if field == "version":
        other.tax_benefit_model_version.version = "2"
    elif field == "variables":
        other.extra_variables = {"person": ["age"]}
    elif field == "file":
        with h5py.File(other.dataset.filepath, "x") as stream:
            stream["age"] = 35
    elif field == "year":
        other.dataset.year += 1
    else:
        other.dataset.name = "different"
    other.ensure()
    assert other.tax_benefit_model_version.runs == 1
    assert first.output_dataset.filepath != other.output_dataset.filepath


@pytest.mark.parametrize("field,kind", [("policy", Policy), ("dynamic", Dynamic)])
def test_opaque_modifier_runs_each_time(tmp_path, field, kind):
    for _ in range(2):
        run = request(tmp_path)
        setattr(run, field, kind(name="opaque", simulation_modifier=lambda sim: sim))
        run.ensure()
        assert run.cache_key is None
        assert run.tax_benefit_model_version.runs == 1


def test_legacy_load_and_targeted_cleanup(tmp_path):
    first = request(tmp_path)
    first.ensure()
    legacy = output_dataset_filepath(first, legacy=True)
    with h5py.File(legacy, "x") as stream:
        stream["year"] = first.dataset.year
    other = request(tmp_path)
    other.id = first.id
    other.dataset.name = "other"
    other.load()
    assert other.output_dataset.filepath == str(legacy)
    other.remove_legacy_output()
    assert not legacy.exists()
    assert Path(first.output_dataset.filepath).exists()


if __name__ == "__main__":
    simulation = request(Path(sys.argv[1]))
    simulation.ensure()
    assert simulation.tax_benefit_model_version.runs == int(sys.argv[2])
