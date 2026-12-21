"""New Zealand population microsimulation through the Axiom rules engine.

Runs a calibrated Microcosm-NZ HDF5 dataset through ``TheAxiomFoundation/rulespec-nz``
via ``microcosm-frame`` (``NZ_SCHEMA`` + ``NZ_NESTING``) and ``axiom-rules-engine``
for the explicit New Zealand 2026-27 tax year (``2026-04-01`` to ``2027-03-31``,
identified by dataset time period ``2026``).

Requirements (source-only dependencies, not yet on PyPI; currently Python 3.14,
plus a Rust toolchain and ``maturin`` for building the native dense extension):

.. code-block:: bash

    # Install mutually dependent Microcosm workspace packages together:
    pip install tables maturin \\
        <microcosm>/packages/microcosm-graph \\
        "<microcosm>/packages/microcosm-frame[axiom]" \\
        <axiom-rules-engine>/python
    maturin build --release --manifest-path <axiom-rules-engine>/python-ext/Cargo.toml
    pip install <axiom-rules-engine>/python-ext/target/wheels/axiom_rules_engine_dense-*.whl

You also need a local checkout of ``TheAxiomFoundation/rulespec-nz`` passed as
``RULESPEC_NZ_ROOT``.

The output is intentionally in memory (``filepath=None``) so it cannot overwrite
the input artifact; set a distinct output filepath explicitly before saving.

Usage (inside the environment prepared above)::

    MICROCOSM_NZ_DATASET=.../microcosm_nz_2026.h5 \\
    RULESPEC_NZ_ROOT=.../rulespec-nz \\
    python examples/new_zealand_axiom_pilot.py
"""

import os

from policyengine.core.simulation import Simulation
from policyengine.tax_benefit_models.nz import (
    ACC_EARNERS_LEVY_EXCLUDING_GST,
    ACC_EARNERS_LEVY_INCLUDING_GST,
    AxiomNewZealandPilot,
    MicrocosmNewZealandDataset,
)

DATASET = os.environ.get("MICROCOSM_NZ_DATASET")
if DATASET is None:
    raise SystemExit(
        "Set MICROCOSM_NZ_DATASET to the Microcosm-NZ pilot dataset's .h5 path."
    )
RULESPEC = os.environ.get("RULESPEC_NZ_ROOT", "~/TheAxiomFoundation/rulespec-nz")

dataset = MicrocosmNewZealandDataset(
    name="microcosm-nz-pilot",
    description="Microcosm-NZ 3-entity synthetic population",
    filepath=DATASET,
    year=2026,
)
model_version = AxiomNewZealandPilot(rulespec_root=RULESPEC, period=2026)

simulation = Simulation(dataset=dataset, tax_benefit_model_version=model_version)
simulation.run()

output = simulation.output_dataset
assert output is not None and output.data is not None
person = output.data.person
acc_incl = person[ACC_EARNERS_LEVY_INCLUDING_GST].sum()
acc_excl = person[ACC_EARNERS_LEVY_EXCLUDING_GST].sum()

print("New Zealand pilot (Axiom engine over Microcosm-NZ, TY2026-27)")
print(
    f"  dataset period {output.year}; policy period {output.policy_period}; "
    f"model {model_version.version}"
)
print(f"  ACC earners' levy (incl. GST)  NZD {acc_incl / 1e9:6.2f}B")
print(f"  ACC earners' levy (excl. GST)  NZD {acc_excl / 1e9:6.2f}B")
